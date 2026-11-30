"""T-1 净值估算：按基金类型切换策略（B 组），估算误差离线可验证。

- holdings：前十大重仓加权（原策略）——主动基金的最优可用近似
  （基准全暴露反而更差，实测 MAE 0.997 vs 1.146pp）
- benchmark：基准指数全暴露——指数基金的最优近似（指数基金满仓跟指数，
  前十大只覆盖约 2/3 权重反而低估；实测 MAE 0.105 vs 0.178pp）

自动规则按基金名称分类（含 指数/ETF/LOF/联接 → 指数基金），可在
fund_config.est_strategy 手工覆盖（auto/holdings/benchmark）。
估算误差用 /api/review/estimate 离线重放验证（v0.2.11）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import pandas as pd

logger = logging.getLogger(__name__)


@dataclass
class NavEstimate:
    fund_code: str
    latest_official_date: str | None
    latest_official_nav: float | None
    estimated_change_pct: float | None  # 相对最新官方净值的估算涨跌
    estimated_nav: float | None


def estimate_nav(nav_history: pd.DataFrame, holdings: pd.DataFrame,
                 index_close: pd.DataFrame, strategy: str = "holdings") -> NavEstimate | None:
    """nav_history: trade_date, nav；holdings: weight；index_close: trade_date, close

    strategy: holdings=前十大加权（默认，兼容旧签名）；benchmark=指数全暴露。
    """
    if nav_history is None or nav_history.empty:
        return None
    latest = nav_history.sort_values("trade_date").iloc[-1]
    est = NavEstimate(
        fund_code="", latest_official_date=str(latest["trade_date"]),
        latest_official_nav=float(latest["nav"]), estimated_change_pct=None, estimated_nav=None,
    )
    if index_close is None or index_close.empty:
        return est
    if strategy == "benchmark":
        idx = index_close.sort_values("trade_date").tail(2)
        if len(idx) < 2:
            return est
        index_change = (float(idx.iloc[-1]["close"]) / float(idx.iloc[-2]["close"]) - 1) * 100
        est.estimated_change_pct = round(index_change, 3)
        est.estimated_nav = round(est.latest_official_nav * (1 + est.estimated_change_pct / 100), 4)
        return est
    if holdings is None or holdings.empty:
        return est

    idx = index_close.sort_values("trade_date").tail(2)
    if len(idx) < 2:
        return est
    index_change = (float(idx.iloc[-1]["close"]) / float(idx.iloc[-2]["close"]) - 1) * 100
    # 持仓集中度折算：前十大通常占 40%~60%，按持仓比例加权的市场暴露
    total_weight = float(holdings["weight"].sum())
    if total_weight <= 0:
        return est
    est.estimated_change_pct = round(index_change * total_weight / 100, 3)
    est.estimated_nav = round(est.latest_official_nav * (1 + est.estimated_change_pct / 100), 4)
    return est
