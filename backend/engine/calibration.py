"""预测概率化校准（ROADMAP C 组）：composite score 能否当「上涨概率」用。

composite score（-1~1，阈值 ±0.25）隐含一个方向判断；若把它显式化为
「未来 N 日上涨概率」，必须回答校准问题——说 60% 涨的时候是否真有约
六成上涨。度量（复盘统一口径：T 信号 → T+1 净值入场 → N 日涨跌）：

- 可靠性分桶：按 score 分 6 桶（强卖→强买），每桶统计样本数、平均
  score、实际上涨频率——观测频率随分数单调上升 = 分数含概率信息
- Brier 分数：p_hat = (score + 1) / 2（线性映射到 0~1）对实际涨跌 y，
  mean((p_hat − y)²)；对照基线 = y 的方差（即恒猜均值/0.5 的朴素预测）
  Brier 显著低于基线且分桶单调 → 分数可作粗概率用，否则不可

真库当前全部 HOLD（无可方向化验证的前向样本属正常积累过程），报告会
诚实标注样本不足；机制随信号历史自然积累。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from ..db import Database
from .review import DEFAULT_HORIZONS, _forward_returns, _load_navs

MIN_SAMPLES = 20
BUCKET_EDGES = (-1.01, -0.5, -0.25, 0.0, 0.25, 0.5, 1.01)
BUCKET_LABELS = ("强卖", "卖", "弱卖", "弱买", "买", "强买")


@dataclass
class CalBucket:
    label: str
    n: int
    mean_score: float | None
    mean_p_hat: float | None
    observed_up_rate: float | None

    def to_dict(self) -> dict:
        return {k: (round(v, 3) if isinstance(v, float) else v)
                for k, v in asdict(self).items()}


@dataclass
class CalibrationReport:
    horizon: int
    n: int                              # 参与校准的信号数（score + 前向收益齐备）
    buckets: list[CalBucket]
    brier: float | None
    brier_baseline: float | None        # 恒猜均值频率的朴素预测 Brier
    brier_skill: float | None           # (基线 − Brier) / 基线，>0 即优于盲猜
    monotonic: bool | None              # 分桶观测频率是否随分数单调不减
    verdict: str = ""

    def to_dict(self) -> dict:
        return {
            "horizon": self.horizon, "n": self.n,
            "buckets": [b.to_dict() for b in self.buckets],
            "brier": round(self.brier, 4) if self.brier is not None else None,
            "brier_baseline": round(self.brier_baseline, 4) if self.brier_baseline is not None else None,
            "brier_skill": round(self.brier_skill, 3) if self.brier_skill is not None else None,
            "monotonic": self.monotonic,
            "verdict": self.verdict,
        }


def _verdict(n: int, skill: float | None, monotonic: bool | None) -> str:
    if n < MIN_SAMPLES:
        return (f"样本不足（{n} < {MIN_SAMPLES} 条含前向收益的信号，积累后重试；"
                "当前历史以 HOLD 为主属正常——HOLD 也参与本报告）")
    assert skill is not None and monotonic is not None
    if skill > 0.05 and monotonic:
        return (f"Brier 优于盲猜 {skill:.0%} 且分桶单调——score 可作为未来 "
                f"上涨概率的粗校准使用（说 60% 涨时实际约六成）")
    if skill > 0.05:
        return "Brier 优于盲猜但分桶不单调——有方向信息，暂不能当概率读数用"
    if monotonic:
        return "分桶单调但 Brier 未优于盲猜——排序有信息，幅度校准不可用"
    return "Brier 未优于盲猜且分桶不单调——score 尚不能当概率用"


def calibration_report(db: Database, fund_code: str | None = None,
                       horizon: int | None = None) -> dict:
    """composite score → 上涨概率的校准报告（复盘统一口径）。"""
    from .review import review_signals  # 自动取信号有效期

    horizon_source = "manual"
    if horizon is None:
        horizon = 5
        try:
            rep = review_signals(db, fund_code)
            if rep.best_horizon:
                horizon, horizon_source = rep.best_horizon, "auto"
        except Exception:  # noqa: BLE001
            pass
    horizons = (int(horizon),)

    rows = db.query(
        """SELECT trade_date, fund_code, composite_score FROM signals
           WHERE composite_score IS NOT NULL ORDER BY trade_date""")
    nav_by_fund = _load_navs(db, fund_code)

    scores: list[float] = []
    ys: list[float] = []
    for r in rows:
        if fund_code and r["fund_code"] != fund_code:
            continue
        score = r["composite_score"]
        if score is None:
            continue
        navs = nav_by_fund.get(r["fund_code"], [])
        if not navs:
            continue
        _, fwd = _forward_returns(navs, r["trade_date"], "BUY", horizons)
        ret = fwd.get(horizons[0])
        if ret is None:
            continue
        scores.append(float(score))
        ys.append(1.0 if ret > 0 else 0.0)  # 「上涨」= 方向化前向收益为正

    n = len(scores)
    buckets: list[CalBucket] = []
    brier = base = None
    monotonic = None
    if n:
        arr = np.array(scores)
        y = np.array(ys)
        p_hat = (arr + 1) / 2
        brier = float(np.mean((p_hat - y) ** 2))
        base = float(np.mean((y.mean() - y) ** 2))
        base = float(base) if base > 1e-12 else 0.25  # y 恒定时退化为常数预测方差
        rates: list[float | None] = []
        for i, label in enumerate(BUCKET_LABELS):
            lo, hi = BUCKET_EDGES[i], BUCKET_EDGES[i + 1]
            mask = (arr > lo) & (arr <= hi)
            k = int(mask.sum())
            buckets.append(CalBucket(
                label=label, n=k,
                mean_score=float(arr[mask].mean()) if k else None,
                mean_p_hat=float(p_hat[mask].mean()) if k else None,
                observed_up_rate=float(y[mask].mean()) if k else None,
            ))
            rates.append(float(y[mask].mean()) if k >= 3 else None)
        filled = [x for x in rates if x is not None]
        monotonic = (len(filled) >= 2
                     and all(a <= b + 1e-9 for a, b in zip(filled, filled[1:])))
    skill = ((base - brier) / base) if (brier is not None and base and base > 1e-12) else None
    report = CalibrationReport(
        horizon=horizon, n=n, buckets=buckets, brier=brier,
        brier_baseline=base, brier_skill=skill, monotonic=monotonic)
    report.verdict = _verdict(n, skill, monotonic)
    return {"horizon": horizons[0], "horizon_source": horizon_source,
            **report.to_dict()}
