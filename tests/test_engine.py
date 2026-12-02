"""编排合成与硬风控测试。"""
from __future__ import annotations

import pytest

from backend.agents.base import AgentOutput
from backend.config import Settings
from backend.engine.orchestrator import synthesize
from backend.engine.risk_control import check


def make_outputs(**overrides) -> dict[str, AgentOutput]:
    base = {
        "technical": AgentOutput(agent="technical", score=0.5, confidence=0.7),
        "valuation": AgentOutput(agent="valuation", score=0.5, confidence=0.7),
        "sentiment": AgentOutput(agent="sentiment", score=0.5, confidence=0.5),
        "risk": AgentOutput(agent="risk", score=0.5, confidence=0.7),
    }
    base.update(overrides)
    return base


def test_synthesize_all_positive_gives_buy():
    settings = Settings()
    sig = synthesize("110022", "测试", "2026-01-01", make_outputs(), settings)
    assert sig.action == "BUY"
    assert sig.composite_score > settings.thresholds.buy
    assert 0 < sig.target_position <= settings.max_single_fund_position


def test_synthesize_low_confidence_downweighted():
    settings = Settings()
    strong_conf = make_outputs()
    # 消息面给出强空观点但置信度极低：应被降权，几乎不影响合成结果
    weak_conf = make_outputs(sentiment=AgentOutput(agent="sentiment", score=-1.0, confidence=0.1))
    a = synthesize("110022", "测试", "2026-01-01", strong_conf, settings)
    b = synthesize("110022", "测试", "2026-01-01", weak_conf, settings)
    assert b.composite_score < a.composite_score, "低置信度的极端观点应被降权"
    assert a.composite_score - b.composite_score < 0.15, "降权后极端观点影响应有限"


def test_synthesize_hold_zone():
    settings = Settings()
    flat = make_outputs(**{k: AgentOutput(agent=k, score=0.05, confidence=0.5) for k in
                           ("technical", "valuation", "sentiment", "risk")})
    sig = synthesize("110022", "测试", "2026-01-01", flat, settings)
    assert sig.action == "HOLD"
    assert sig.target_position == 0.0


def test_risk_blocks_buy_over_cash_buffer():
    """组合总仓 95% 已达现金缓冲下限 → 现金缓冲拦截（fail 边界语义）。"""
    settings = Settings()
    sig = synthesize("110022", "测试", "2026-01-01", make_outputs(), settings)
    sig.target_position = 0.5
    result = check(sig, settings, current_position=0.2, portfolio_drawdown=-0.05,
                   portfolio_totals={"total_position": 0.95, "sector": None,
                                     "sector_total": None})
    assert not result.passed
    assert any(c["name"] == "现金缓冲" and not c["passed"] for c in result.checks)


def test_risk_blocks_buy_on_deep_drawdown():
    settings = Settings()
    sig = synthesize("110022", "测试", "2026-01-01", make_outputs(), settings)
    result = check(sig, settings, current_position=0.0, portfolio_drawdown=-0.20)
    assert not result.passed
    assert any(c["name"] == "组合最大回撤" and not c["passed"] for c in result.checks)


def test_risk_fail_closed_when_position_unknown():
    settings = Settings()
    sig = synthesize("110022", "测试", "2026-01-01", make_outputs(), settings)
    result = check(sig, settings, current_position=None, portfolio_drawdown=None)
    assert not result.passed, "仓位数据缺失时必须 fail-closed"


def test_risk_sell_always_passes():
    settings = Settings()
    sig = synthesize("110022", "测试", "2026-01-01", make_outputs(), settings)
    sig.action = "SELL"
    sig.target_position = 0.0
    result = check(sig, settings, current_position=None, portfolio_drawdown=None)
    assert result.passed


# ---------- 行业集中度（C 组）----------

def _sector_signal(target: float = 0.3):
    settings = Settings()
    sig = synthesize("161725", "白酒", "2026-01-01", make_outputs(), settings)
    sig.target_position = target
    return sig, settings


def test_sector_cap_blocks_buy_when_exceeded():
    """板块合计 0.7 已超上限 0.6 → 拦截并提示先减仓。"""
    sig, settings = _sector_signal(0.3)
    result = check(sig, settings, current_position=0.2, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.9, "sector": "白酒",
                                     "sector_total": 0.7})
    assert not result.passed
    sector_check = next(c for c in result.checks if c["name"] == "行业集中度")
    assert not sector_check["passed"] and "白酒" in sector_check["detail"]
    assert "先减仓" in sector_check["detail"]


def test_sector_cap_passes_within():
    sig, settings = _sector_signal(0.1)   # 0.45 + 0.1 = 0.55 ≤ 0.6
    result = check(sig, settings, current_position=0.2, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.65, "sector": "白酒",
                                     "sector_total": 0.45})
    assert result.passed


def test_sector_cap_disabled_when_zero():
    sig, settings = _sector_signal(0.3)
    settings.max_sector_concentration = 0
    result = check(sig, settings, current_position=0.2, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.65, "sector": "白酒",
                                     "sector_total": 0.45})
    assert not any(c["name"] == "行业集中度" for c in result.checks)


def test_sector_cap_ignores_fund_without_sector():
    sig, settings = _sector_signal(0.3)
    result = check(sig, settings, current_position=0.5, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.5, "sector": None,
                                     "sector_total": None})
    assert not any(c["name"] == "行业集中度" for c in result.checks)


def test_sell_not_blocked_by_sector_cap():
    sig, settings = _sector_signal(0.0)
    sig.action = "SELL"
    result = check(sig, settings, current_position=0.2, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.65, "sector": "白酒",
                                     "sector_total": 0.45})
    assert result.passed
    assert not any(c["name"] == "行业集中度" for c in result.checks)


def test_cash_buffer_clamps_to_headroom_when_actionable():
    """组合 0.85 → 现金余量 0.05 → 允许目标 0.15（现仓 0.1 + 余量）→ clamp 可执行。"""
    sig, settings = _sector_signal(0.3)
    result = check(sig, settings, current_position=0.1, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.85, "sector": None,
                                     "sector_total": None})
    assert result.passed
    cash = next(c for c in result.checks if c["name"] == "现金缓冲")
    assert cash["passed"] and cash.get("clamped")
    assert result.target_position == pytest.approx(0.15)


def test_cash_buffer_vetoes_when_no_room():
    """组合 0.95 超 0.9 红线 → 无加仓空间 → 拦截。"""
    sig, settings = _sector_signal(0.3)
    result = check(sig, settings, current_position=0.1, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.95, "sector": None,
                                     "sector_total": None})
    cash = next(c for c in result.checks if c["name"] == "现金缓冲")
    assert not cash["passed"] and "先减仓" in cash["detail"]
    assert not result.passed


def test_clamp_real_scenario_baijiu_actionable():
    """真实场景：组合 0.55 / 白酒板块 0.2 / 现仓 0.2 / 建议 0.4 →
    单基上限 0.3 最紧 → 可执行「加仓至 30%」。"""
    sig, settings = _sector_signal(0.4)
    result = check(sig, settings, current_position=0.2, portfolio_drawdown=-0.03,
                   portfolio_totals={"total_position": 0.55, "sector": "白酒",
                                     "sector_total": 0.2})
    assert result.passed
    assert result.target_position == pytest.approx(0.3)
    clamped = [c for c in result.checks if c.get("clamped")]
    assert any("单基仓位上限" in c["name"] for c in clamped)
    assert "限额内降仓" in result.summary


def test_clamp_not_applied_when_within_limits():
    sig, settings = _sector_signal(0.1)
    result = check(sig, settings, current_position=0.05, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.2, "sector": None,
                                     "sector_total": None})
    assert result.passed and result.target_position == pytest.approx(0.1)
    assert not any(c.get("clamped") for c in result.checks)
