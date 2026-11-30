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
    settings = Settings()
    sig = synthesize("110022", "测试", "2026-01-01", make_outputs(), settings)
    sig.target_position = 0.5
    result = check(sig, settings, current_position=0.6, portfolio_drawdown=-0.05)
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
    sig, settings = _sector_signal(0.3)   # cap 0.6：板块现仓 0.45 + 0.3 = 0.75 超限
    result = check(sig, settings, current_position=0.2, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.65, "sector": "白酒",
                                     "sector_total": 0.45})
    assert not result.passed
    sector_check = next(c for c in result.checks if c["name"] == "行业集中度")
    assert not sector_check["passed"] and "白酒" in sector_check["detail"]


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


def test_cash_buffer_uses_portfolio_total_when_provided():
    """组合口径：单基金 0.1 + 目标 0.3 单看没超，但组合已 0.7 + 0.3 超 1−缓冲 0.9。"""
    sig, settings = _sector_signal(0.3)
    result = check(sig, settings, current_position=0.1, portfolio_drawdown=None,
                   portfolio_totals={"total_position": 0.7, "sector": None,
                                     "sector_total": None})
    cash = next(c for c in result.checks if c["name"] == "现金缓冲")
    assert not cash["passed"] and "组合总仓位 70%" in cash["detail"]


def test_cash_buffer_falls_back_to_single_fund_without_totals():
    """兼容旧调用：无组合口径时退回单基金仓位。"""
    sig, settings = _sector_signal(0.3)
    result = check(sig, settings, current_position=0.7, portfolio_drawdown=None)
    cash = next(c for c in result.checks if c["name"] == "现金缓冲")
    assert not cash["passed"] and "组合总仓位 70%" in cash["detail"]
