"""市场状态因子（ROADMAP C 组·宏观因子第一层）：牛市 / 震荡 / 熊市判别。

纯确定性计算（无 LLM、无外部新数据源），以基金基准指数的收盘序列为输入：

- 趋势分量：收盘价相对 120 日均线的偏离（±10% 满档）
- 回撤分量：相对 250 日峰值的回撤深度（-20% 满档，只扣分不加分）
- score = 0.6 × 趋势 + 0.4 × 回撤，∈ [-1, 1]；≥0.3 牛市 / ≤-0.3 熊市 / 其间震荡

用途（编排层保守修正，熊市单方向收紧）：熊市时买入阈值 ×1.3、目标仓位
系数 ×0.7——危机环境提高入场门槛、压缩建议仓位；牛市不放大（不追高），
震荡不干预。数据不足（<130 日）返回 unknown，不修正。

这是「宏观/市场状态因子」的最小可行层；后续可扩展 VIX 类波动率指数、
信用利差等跨资产输入（ROADMAP C 组余项）。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd


@dataclass
class MarketRegime:
    state: str                 # 牛市 / 震荡 / 熊市 / unknown
    score: float               # -1 ~ 1（越大越接近牛市）
    ma_rel_pct: float | None   # 收盘相对 MA120 偏离 %
    drawdown_pct: float | None  # 相对 250 日峰值回撤 %
    samples: int

    def to_dict(self) -> dict:
        return asdict(self)


def compute_regime(index_close: pd.DataFrame, ma_window: int = 120,
                   peak_window: int = 250) -> MarketRegime:
    """index_close: trade_date, close 列，升序。"""
    unknown = MarketRegime("unknown", 0.0, None, None, 0)
    if index_close is None or index_close.empty:
        return unknown
    closes = index_close.dropna(subset=["close"]).sort_values("trade_date")["close"].astype(float)
    if len(closes) < ma_window + 5:
        return unknown
    close = float(closes.iloc[-1])
    ma = float(closes.tail(ma_window).mean())
    peak = float(closes.tail(peak_window).max()) if len(closes) >= 30 else close
    if ma <= 0 or peak <= 0:
        return unknown

    ma_rel = (close / ma - 1) * 100
    drawdown = (close / peak - 1) * 100 if peak > close else (close / peak - 1) * 100
    trend = float(np.clip(ma_rel / 10.0, -1, 1))
    dd_score = float(np.clip(drawdown / 20.0, -1, 0))
    score = round(0.6 * trend + 0.4 * dd_score, 3)

    state = "牛市" if score >= 0.3 else ("熊市" if score <= -0.3 else "震荡")
    return MarketRegime(state, score, round(ma_rel, 2), round(drawdown, 2), len(closes))


def apply_regime_modifier(action: str, target: float, threshold_buy: float,
                          score: float, regime: MarketRegime
                          ) -> tuple[str, float, float, str | None]:
    """熊市保守修正：买入阈值 ×1.3、目标仓位 ×0.7。返回 (action, target, new_threshold, note)。

    score 为综合信号分：熊市中 BUY 综合分不足以通过收紧后的阈值 → HOLD；
    通过则保留 BUY 但目标仓位压缩。仅熊市生效（牛市不追高、震荡不干预）。
    """
    if regime.state != "熊市":
        return action, target, threshold_buy, None
    new_threshold = round(threshold_buy * 1.3, 4)
    note = (f"[regime] 市场状态：熊市（得分 {regime.score}，距 MA120 {regime.ma_rel_pct:+.1f}%，"
            f"距峰值 {regime.drawdown_pct:+.1f}%）——买入阈值收紧至 {new_threshold:.3f}、仓位系数 0.7")
    if action == "BUY":
        if score < new_threshold:  # 综合分不足以通过收紧后的门槛 → HOLD
            return "HOLD", target, new_threshold, note
        return "BUY", round(target * 0.7, 3), new_threshold, note
    return action, target, new_threshold, note
