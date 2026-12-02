"""市场状态因子测试：牛/熊/震荡判别 + 熊市保守修正（C 组·宏观因子）。"""
from __future__ import annotations

import pandas as pd
import pytest

from backend.factors.market_regime import apply_regime_modifier, compute_regime


def _df(closes: list[float]) -> pd.DataFrame:
    days = pd.bdate_range("2025-01-01", periods=len(closes)).strftime("%Y-%m-%d")
    return pd.DataFrame({"trade_date": days, "close": closes})


def test_uptrend_is_bull():
    df = _df([100.0 * (1.004 ** i) for i in range(200)])
    r = compute_regime(df)
    assert r.state == "牛市" and r.score >= 0.3 and r.ma_rel_pct > 0


def test_downtrend_is_bear():
    df = _df([100.0 * (0.995 ** i) for i in range(200)])
    r = compute_regime(df)
    assert r.state == "熊市" and r.score <= -0.3 and r.drawdown_pct < 0


def test_flat_is_neutral():
    df = _df([100.0 + 2 * ((-1) ** i) for i in range(200)])  # ±2 震荡
    r = compute_regime(df)
    assert r.state in ("震荡",) and -0.3 < r.score < 0.3


def test_insufficient_data_unknown():
    df = _df([100.0] * 50)
    r = compute_regime(df)
    assert r.state == "unknown" and r.samples < 130


def test_bear_tightens_buy_threshold():
    """熊市：综合分不足以通过收紧阈值（0.25×1.3=0.325）→ BUY 压 HOLD。"""
    regime = compute_regime(_df([100.0 * (0.995 ** i) for i in range(200)]))
    action, target, th, note = apply_regime_modifier("BUY", 0.3, 0.25, 0.3, regime)
    assert action == "HOLD" and note and "熊市" in note
    assert th == pytest.approx(0.325)


def test_bear_clamps_target_when_score_still_passes():
    """熊市但综合分 0.5 ≥ 0.325 → 保留 BUY，目标仓位 ×0.7。"""
    regime = compute_regime(_df([100.0 * (0.995 ** i) for i in range(200)]))
    action, target, th, note = apply_regime_modifier("BUY", 0.5, 0.25, 0.5, regime)
    assert action == "BUY" and target == pytest.approx(0.35)
    assert th == pytest.approx(0.325)


def test_bear_sell_passes_through():
    regime = compute_regime(_df([100.0 * (0.995 ** i) for i in range(200)]))
    action, target, th, note = apply_regime_modifier("SELL", 0.0, 0.25, -0.5, regime)
    assert action == "SELL" and target == 0.0 and note is not None


def test_bull_no_modifier():
    """牛市不放大（不追高）——动作/阈值原样。"""
    regime = compute_regime(_df([100.0 * (1.004 ** i) for i in range(200)]))
    action, target, th, note = apply_regime_modifier("BUY", 0.3, 0.25, 0.3, regime)
    assert action == "BUY" and target == 0.3 and th == 0.25 and note is None


def test_unknown_no_modifier():
    from backend.factors.market_regime import MarketRegime
    action, _, th, note = apply_regime_modifier(
        "BUY", 0.3, 0.25, 0.4, MarketRegime("unknown", 0.0, None, None, 0))
    assert action == "BUY" and th == 0.25 and note is None


def test_bear_note_percent_format_single():
    """回归：drawdown_pct 已是百分数，note 不得二次乘 100（曾出现 -3291%）。"""
    import pandas as pd
    from backend.factors.market_regime import apply_regime_modifier, compute_regime
    df = pd.DataFrame({"trade_date": pd.bdate_range("2025-01-01", periods=200).strftime("%Y-%m-%d"),
                       "close": [100.0 * (0.995 ** i) for i in range(200)]})
    regime = compute_regime(df)
    _, _, _, note = apply_regime_modifier("SELL", 0.0, 0.25, -0.5, regime)
    assert "3291" not in note
    assert f"{regime.drawdown_pct:+.1f}%" in note
