"""因子失效监控（ROADMAP C 组）：因子 IC 反向/退化时告警，提示模型退化。

生产编排层消费的是「因子族 → Agent 权重」的固定映射；因子一旦在标的
上反向（如白酒动量的反转效应），固定权重会让对应 Agent 系统性反向贡献。
本模块对每只基金跑生产同款的因子 IC 检验，把「方向相反」的因子挑出来
分级告警：

- degraded（红）：显著反向（|t| ≥ 2 且 IC < 0）——统计确定的反向，必须处理
- watch（黄）：方向相反（IC < 0 且滚动窗口负多正少）——疑似退化，观察
- ok：方向正确（无论显著与否）

「连续为负」的实用口径 = ic_win_rate（滚动 30 日窗口 IC > 0 的比例）低，
即大部分时间段反向——等价于滚动意义上的连续为负。

处置建议：IC 自适应调权开启时会自动降权/反向使用（监控只做确认）；
未开启时提示去设置页开启，或手工调低对应 Agent 权重。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import pandas as pd

from ..config import FundSpec, Settings
from ..db import Database
from .factor_eval import evaluate_all_factors


@dataclass
class FactorHealthItem:
    """单个因子的健康状态（在 factor_eval 报告字段之上分级）。"""
    factor: str
    label: str
    samples: int
    rank_ic: float
    ic_tstat: float
    ic_win_rate: float
    verdict: str          # 因子检验原判（显著反向 / 方向相反 / …）
    status: str           # ok / watch / degraded / insufficient
    advice: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class FundFactorHealth:
    fund_code: str
    fund_name: str
    factors: list[FactorHealthItem] = field(default_factory=list)

    @property
    def degraded(self) -> list[FactorHealthItem]:
        return [f for f in self.factors if f.status == "degraded"]

    @property
    def watch(self) -> list[FactorHealthItem]:
        return [f for f in self.factors if f.status == "watch"]

    def to_dict(self) -> dict:
        return {"fund_code": self.fund_code, "fund_name": self.fund_name,
                "factors": [f.to_dict() for f in self.factors],
                "degraded_count": len(self.degraded), "watch_count": len(self.watch)}


def _classify(rep, ic_weighting_on: bool) -> FactorHealthItem:
    if rep.verdict == "样本不足":
        status, advice = "insufficient", "样本不足，不下结论"
    elif rep.verdict == "显著反向":
        status = "degraded"
        advice = ("因子显著反向：IC 自适应调权会自动反向使用并降权 ×0.7" if ic_weighting_on
                  else "因子显著反向且 IC 调权未开启——建议设置页开启，或手工调低对应 Agent 权重")
    elif rep.rank_ic < 0 and rep.ic_win_rate < 0.45:
        status = "watch"
        advice = ("方向相反但未显著：IC 调权已自动降权 ×0.5" if ic_weighting_on
                  else "方向相反但未显著：观察下一个报告期，或提前开启 IC 调权自动降权")
    else:
        status, advice = "ok", ""
    return FactorHealthItem(
        factor=rep.factor, label=rep.label, samples=rep.samples,
        rank_ic=rep.rank_ic, ic_tstat=rep.ic_tstat, ic_win_rate=rep.ic_win_rate,
        verdict=rep.verdict, status=status, advice=advice,
    )


def factor_health(db: Database, funds: list[FundSpec], settings: Settings,
                  fund_code: str | None = None) -> dict:
    """逐基金因子健康体检。返回 {funds, degraded_total, watch_total, verdict}。"""
    names = {f.code: f.name for f in funds}
    nav_all = db.query(
        """SELECT fund_code, trade_date, nav FROM fund_nav
           WHERE nav IS NOT NULL ORDER BY fund_code, trade_date""")
    nav_map: dict[str, list[dict]] = {}
    for r in nav_all:
        nav_map.setdefault(r["fund_code"], []).append(
            {"trade_date": r["trade_date"], "nav": float(r["nav"])})
    idx_map: dict[str, list[dict]] = {}
    for r in db.query(
            """SELECT index_code, trade_date, pe, pb, close, pe_percentile, pb_percentile
               FROM index_daily ORDER BY index_code, trade_date"""):
        idx_map.setdefault(r["index_code"], []).append(dict(r))

    out: list[FundFactorHealth] = []
    for fund in funds:
        if fund_code and fund.code != fund_code:
            continue
        nav_df = pd.DataFrame(nav_map.get(fund.code, []))
        val_df = pd.DataFrame(idx_map.get(fund.effective_valuation_index(), []))
        reports = evaluate_all_factors(
            nav_df, val_df,
            tuple(settings.momentum_windows), tuple(settings.momentum_windows_weights),
            settings.valuation_percentile_window)
        items = [_classify(r, settings.ic_weighting_enabled) for r in reports]
        out.append(FundFactorHealth(fund.code, names.get(fund.code, fund.code), items))

    degraded_total = sum(len(f.degraded) for f in out)
    watch_total = sum(len(f.watch) for f in out)
    if not out or all(not f.factors for f in out):
        verdict = "无可检验因子（净值历史或指数数据不足）"
    elif degraded_total:
        verdict = (f"{degraded_total} 个因子显著反向"
                   + ("——IC 调权自动处置中" if settings.ic_weighting_enabled
                      else "——IC 调权未开启，建议设置页开启或手工降权"))
    elif watch_total:
        verdict = f"{watch_total} 个因子方向相反（未显著），观察中"
    else:
        verdict = "全部因子方向正常，无退化迹象"
    return {"funds": [f.to_dict() for f in out],
            "degraded_total": degraded_total, "watch_total": watch_total,
            "ic_weighting_enabled": settings.ic_weighting_enabled,
            "verdict": verdict}
