"""T-1 净值估算误差度量（ROADMAP A 组）：离线重放，预测 vs 官方。

生产口径复现：T 日盘中用「T-1 官方净值 + 指数近两日涨跌 × 前十大合计
权重」估算 T 日净值（factors.nav_estimate，生产同款函数）。本模块对每个
历史净值日 T 用 ≤T 数据重放该估算，与官方净值对照：

    估算涨跌 = (close[T]/close[T-1] − 1) × Σ权重/100
    官方涨跌 = nav[T]/nav[T-1] − 1
    误差(pp) = 估算涨跌 − 官方涨跌

度量：偏差（均值，系统性高估/低估）、MAE、RMSE、方向命中率；逐基金与
合并口径。

结论解读（服务 B 组决策）：MAE ≤ 0.3pp 估算可信（盘中辅助足够，ML 无
必要）；≤ 0.6pp 可作参考（主要误差源为前十大暴露近似与换仓期漂移）；
> 0.6pp 误差偏大——此时才值得评估 B 组精度提升（更好的 proxy 或 ML）。
全程 ≤T 数据，无未来信息；同库重放确定可复现。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..config import FundSpec
from ..db import Database

MIN_SAMPLES = 20


@dataclass
class FundEstimateStat:
    fund_code: str
    fund_name: str
    samples: int
    bias_pp: float | None      # 误差均值（+ 高估 − 低估）
    mae_pp: float | None
    rmse_pp: float | None
    direction_hit_rate: float | None

    def to_dict(self) -> dict:
        return {k: (round(v, 3) if isinstance(v, float) else v)
                for k, v in self.__dict__.items()}


@dataclass
class EstimateEvalReport:
    funds: list[FundEstimateStat] = field(default_factory=list)
    pooled: FundEstimateStat | None = None
    verdict: str = ""

    def to_dict(self) -> dict:
        return {"funds": [f.to_dict() for f in self.funds],
                "pooled": self.pooled.to_dict() if self.pooled else None,
                "verdict": self.verdict}


def _stats(code: str, name: str, errs: list[float], hits: list[int]) -> FundEstimateStat:
    import numpy as np
    if not errs:
        return FundEstimateStat(code, name, 0, None, None, None, None)
    arr = np.array(errs)
    return FundEstimateStat(
        fund_code=code, fund_name=name, samples=len(errs),
        bias_pp=float(arr.mean()), mae_pp=float(np.abs(arr).mean()),
        rmse_pp=float(np.sqrt((arr ** 2).mean())),
        direction_hit_rate=float(np.mean(hits)) if hits else None,
    )


def _verdict(pooled: FundEstimateStat | None) -> str:
    if pooled is None or pooled.mae_pp is None or pooled.samples < MIN_SAMPLES:
        return (f"样本不足（需 ≥{MIN_SAMPLES} 条「净值日 × 指数与持仓可用」的"
                "重放样本，随净值历史积累）")
    mae = pooled.mae_pp
    bias = pooled.bias_pp or 0.0
    hit = pooled.direction_hit_rate or 0.0
    base = (f"MAE {mae:.2f}pp · 偏差 {bias:+.2f}pp · 方向命中 {hit:.0%}"
            f"（{pooled.samples} 个净值日重放）")
    if mae <= 0.3:
        return base + "——估算可信，盘中辅助输入足够，B 组 ML 无必要"
    if mae <= 0.6:
        return base + "——可作辅助参考；主要误差源是前十大暴露近似与换仓期漂移，B 组 ML 暂无必要"
    return base + "——误差偏大：优先排查换仓期漂移与指数映射，再评估 B 组精度提升/ML"


def evaluate_nav_estimate(db: Database, funds: list[FundSpec],
                          fund_names: dict[str, str] | None = None,
                          fund_code: str | None = None) -> EstimateEvalReport:
    """逐基金重放 T-1 估算并对照官方净值。"""
    from ..factors.nav_estimate import estimate_nav
    import pandas as pd

    names = fund_names or {}
    nav_all = db.query(
        """SELECT fund_code, trade_date, nav FROM fund_nav
           WHERE nav IS NOT NULL ORDER BY fund_code, trade_date""")
    idx_all = db.query(
        """SELECT index_code, trade_date, close FROM index_daily
           WHERE close IS NOT NULL ORDER BY index_code, trade_date""")
    hold_all = db.query(
        """SELECT fund_code, report_date, weight FROM fund_holdings
           ORDER BY fund_code, report_date""")
    nav_map: dict[str, list[tuple[str, float]]] = {}
    for r in nav_all:
        nav_map.setdefault(r["fund_code"], []).append((r["trade_date"], float(r["nav"])))
    idx_map: dict[str, list[tuple[str, float]]] = {}
    for r in idx_all:
        idx_map.setdefault(r["index_code"], []).append((r["trade_date"], float(r["close"])))
    hold_map: dict[str, list[tuple[str, float]]] = {}
    for r in hold_all:
        hold_map.setdefault(r["fund_code"], []).append((r["report_date"], float(r["weight"])))

    report = EstimateEvalReport()
    pooled_errs: list[float] = []
    pooled_hits: list[int] = []

    for fund in funds:
        if fund_code and fund.code != fund_code:
            continue
        navs = nav_map.get(fund.code, [])
        idx = idx_map.get(fund.benchmark_index, [])
        holds = hold_map.get(fund.code, [])
        errs: list[float] = []
        hits: list[int] = []
        for i in range(1, len(navs)):
            t_date, t_nav = navs[i]
            prev_nav = navs[i - 1][1]
            closes = [(d, c) for d, c in idx if d <= t_date]
            if len(closes) < 2:
                continue
            index_change = (closes[-1][1] / closes[-2][1] - 1) * 100
            reports = [d for d, _ in holds if d <= t_date]
            if not reports:
                continue
            latest_report = max(reports)
            total_weight = sum(w for d, w in holds if d == latest_report)
            if total_weight <= 0:
                continue
            nav_df = pd.DataFrame(navs[:i], columns=["trade_date", "nav"])
            hold_df = pd.DataFrame(
                [{"weight": w} for d, w in holds if d == latest_report])
            idx_df = pd.DataFrame(closes, columns=["trade_date", "close"])
            est = estimate_nav(nav_df, hold_df, idx_df)
            if est is None or est.estimated_change_pct is None:
                # 生产函数自身的护栏（空数据/零权重）；此处权重已校验，等价计算
                est_change = round(index_change * total_weight / 100, 3)
            else:
                est_change = est.estimated_change_pct
            off_change = (t_nav / prev_nav - 1) * 100
            errs.append(est_change - off_change)
            pooled_errs.append(errs[-1])
            if abs(off_change) > 1e-9:
                hits.append(1 if (est_change > 0) == (off_change > 0) else 0)
                pooled_hits.append(hits[-1])
        report.funds.append(_stats(fund.code, names.get(fund.code, fund.code), errs, hits))

    n_pooled = len(pooled_errs)
    report.pooled = _stats("", "合并", pooled_errs, pooled_hits) if n_pooled else None
    report.verdict = _verdict(report.pooled)
    return report
