"""T-1 净值估算策略对比与误差度量（v0.2.12：按基金类型切换估算策略）。

对每个历史净值日用 ≤当日 数据离线重放**两种**估算策略（生产同款函数）：

- holdings：前十大重仓加权——主动基金的最优可用近似（v0.2.12 实测消费
  MAE 0.997 优于 benchmark 1.146pp）
- benchmark：基准指数全暴露——指数基金满仓跟指数，前十大只覆盖约 2/3
  权重反而低估（实测白酒 LOF benchmark MAE 0.105 vs holdings 0.178pp）

自动规则（fund.effective_est_strategy）：名称含 指数/ETF/LOF/联接 →
benchmark，否则 holdings；fund_config.est_strategy 可手工覆盖。

度量：偏差/MAE/RMSE/类型（两策略并排），标注生效策略与数据推荐（MAE
更小者）；合并口径分策略统计 + 按生效策略汇出总判定。判定门槛：MAE
≤0.3pp 估算可信（ML 无必要）· ≤0.6pp 可作辅助参考 · >0.6pp 再评估。
全程 ≤T 数据无未来信息，同库重放确定可复现。
"""
from __future__ import annotations

import numpy as np
from dataclasses import dataclass, field

from ..config import FundSpec
from ..db import Database

MIN_SAMPLES = 20
STRATEGIES = ("holdings", "benchmark")


@dataclass
class StrategyStat:
    bias_pp: float | None = None
    mae_pp: float | None = None
    rmse_pp: float | None = None
    direction_hit_rate: float | None = None

    def to_dict(self) -> dict:
        return {k: (round(v, 3) if isinstance(v, float) else v)
                for k, v in self.__dict__.items()}


@dataclass
class FundEstimateStat:
    fund_code: str
    fund_name: str
    samples: int
    est_strategy: str
    recommended: str = ""
    holdings: StrategyStat = field(default_factory=StrategyStat)
    benchmark: StrategyStat = field(default_factory=StrategyStat)

    def to_dict(self) -> dict:
        return {
            "fund_code": self.fund_code,
            "fund_name": self.fund_name,
            "samples": self.samples,
            "est_strategy": self.est_strategy,
            "recommended": self.recommended,
            "holdings": self.holdings.to_dict(),
            "benchmark": self.benchmark.to_dict(),
        }


@dataclass
class EstimateEvalReport:
    funds: list[FundEstimateStat] = field(default_factory=list)
    pooled: dict = field(default_factory=dict)
    verdict: str = ""

    def to_dict(self) -> dict:
        return {
            "funds": [f.to_dict() for f in self.funds],
            "pooled": {k: v.to_dict() if isinstance(v, StrategyStat) else v
                       for k, v in self.pooled.items()},
            "verdict": self.verdict,
        }

    def finalize(self) -> None:
        for f in self.funds:
            candidates = [(s, getattr(f, s).mae_pp) for s in STRATEGIES
                          if getattr(f, s).mae_pp is not None]
            f.recommended = (min(candidates, key=lambda c: c[1])[0]
                             if candidates else f.est_strategy)
        by_strategy: dict[str, tuple[list[float], list[int]]] = {
            s: ([], []) for s in STRATEGIES}
        eff_errs: list[float] = []
        eff_hits: list[int] = []
        for f in self.funds:
            for s in STRATEGIES:
                errs, hits = self._per_fund[(f.fund_code, s)]
                by_strategy[s][0].extend(errs)
                by_strategy[s][1].extend(hits)
            errs, hits = self._per_fund[(f.fund_code, f.est_strategy)]
            eff_errs.extend(errs)
            eff_hits.extend(hits)
        self.pooled = {s: self._stats(*by_strategy[s]).to_dict() for s in STRATEGIES}
        eff = self._stats(eff_errs, eff_hits)
        self.pooled["effective"] = eff.to_dict()
        self.verdict = self._verdict(eff)

    _per_fund: dict[tuple[str, str], tuple[list[float], list[int]]] = field(
        default_factory=dict, repr=False)

    def _stats(self, errs: list[float], hits: list[int]) -> StrategyStat:
        if not errs:
            return StrategyStat()
        arr = np.array(errs)
        return StrategyStat(
            bias_pp=float(arr.mean()),
            mae_pp=float(np.abs(arr).mean()),
            rmse_pp=float(np.sqrt((arr ** 2).mean())),
            direction_hit_rate=float(np.mean(hits)) if hits else None,
        )

    def _verdict(self, eff: StrategyStat) -> str:
        n = sum(f.samples for f in self.funds)
        if eff.mae_pp is None or n < MIN_SAMPLES:
            return (f"样本不足（需 ≥{MIN_SAMPLES} 条「净值日 × 指数与持仓可用」的"
                    "重放样本，随净值历史积累）")
        mae, bias = eff.mae_pp, eff.bias_pp or 0.0
        hit = eff.direction_hit_rate or 0.0
        mismatch = sum(1 for f in self.funds
                       if f.recommended and f.recommended != f.est_strategy)
        base = (f"MAE {mae:.2f}pp · 偏差 {bias:+.2f}pp · 方向命中 {hit:.0%}"
                f"（{n} 个净值日重放，生效策略）")
        if mismatch:
            base += f"；{mismatch} 只基金的数据推荐与生效策略不同（表内标注）"
        if mae <= 0.3:
            return base + "——估算可信，盘中辅助输入足够，B 组 ML 无必要"
        if mae <= 0.6:
            return base + "——可作辅助参考；主要误差源是前十大暴露近似与换仓期漂移"
        return base + "——误差偏大：优先排查换仓期漂移与指数映射，再评估精度提升/ML"


def evaluate_nav_estimate(db: Database, funds: list[FundSpec],
                          fund_names: dict[str, str] | None = None,
                          fund_code: str | None = None) -> EstimateEvalReport:
    """逐基金重放两种估算策略并对照官方净值。"""
    import pandas as pd
    from ..factors.nav_estimate import estimate_nav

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
    for fund in funds:
        if fund_code and fund.code != fund_code:
            continue
        navs = nav_map.get(fund.code, [])
        idx = idx_map.get(fund.benchmark_index, [])
        holds = hold_map.get(fund.code, [])
        errs: dict[str, list[float]] = {s: [] for s in STRATEGIES}
        hits: dict[str, list[int]] = {s: [] for s in STRATEGIES}
        for i in range(1, len(navs)):
            t_date, t_nav = navs[i]
            prev_nav = navs[i - 1][1]
            closes = [(d, c) for d, c in idx if d <= t_date]
            if len(closes) < 2:
                continue
            reports = [d for d, _ in holds if d <= t_date]
            if not reports:
                continue
            latest_report = max(reports)
            total_weight = sum(w for d, w in holds if d == latest_report)
            if total_weight <= 0 and fund.effective_est_strategy() != "benchmark":
                continue
            nav_df = pd.DataFrame(navs[:i], columns=["trade_date", "nav"])
            idx_df = pd.DataFrame(closes, columns=["trade_date", "close"])
            hold_df = pd.DataFrame(
                [{"weight": w} for d, w in holds if d == latest_report])
            off_change = (t_nav / prev_nav - 1) * 100
            for s in STRATEGIES:
                if s == "holdings" and total_weight <= 0:
                    continue
                est = estimate_nav(nav_df, hold_df, idx_df, strategy=s)
                if est is None or est.estimated_change_pct is None:
                    continue
                err = est.estimated_change_pct - off_change
                errs[s].append(err)
                if abs(off_change) > 1e-9:
                    hits[s].append(1 if (est.estimated_change_pct > 0) == (off_change > 0) else 0)
        stat = FundEstimateStat(
            fund_code=fund.code, fund_name=names.get(fund.code, fund.code),
            samples=len(errs["holdings"]) or len(errs["benchmark"]),
            est_strategy=fund.effective_est_strategy(),
            holdings=report._stats(errs["holdings"], hits["holdings"]),
            benchmark=report._stats(errs["benchmark"], hits["benchmark"]),
        )
        report.funds.append(stat)
        for s in STRATEGIES:
            report._per_fund[(fund.code, s)] = (errs[s], hits[s])

    report.finalize()
    return report
