"""盘中决策测试：15:00 前生成当日操作 / 与正式信号分表 / 推送三态（执行衔接）。"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from backend.config import AppConfig, Settings
from backend.contracts import AgentOutputModel
from backend.db import Database
from backend.engine.pipeline import Pipeline

DAYS = pd.bdate_range("2026-06-01", periods=40).strftime("%Y-%m-%d").tolist()


def _stub_pipeline(app_config, db, action="BUY", score=0.6):
    from backend.agents.base import AgentOutput, BaseAgent

    class StubAgent(BaseAgent):
        def __init__(self, name, output):
            self.name = name
            self._out = output

        def analyze(self, ctx):
            return self._out

    pipe = Pipeline(app_config, db)
    out = AgentOutput(agent="technical", score=score, direction=action,
                      confidence=0.9, summary="桩输出")
    pipe.agents = [
        StubAgent("technical", out),
        StubAgent("valuation", AgentOutput(agent="valuation", score=0.0, direction="HOLD",
                                           confidence=0.1, summary="桩")),
        StubAgent("sentiment", AgentOutput(agent="sentiment", score=0.0, direction="HOLD",
                                           confidence=0.1, summary="桩")),
        StubAgent("risk", AgentOutput(agent="risk", score=0.0, direction="HOLD",
                                      confidence=0.1, summary="桩")),
    ]
    sent = []
    pipe.notifier = type("N", (), {"send": lambda *a, **k: None,
                                   "send_intraday": lambda self, sigs, ctx=None: sent.append(sigs)})()
    pipe._sent = sent
    return pipe


def _seed_db(app_config, db):
    db.upsert_nav([(f.code, d, 1.0 + i * 1e-3, 1.0 + i * 1e-3)
                   for f in app_config.funds for i, d in enumerate(DAYS)])


def _trading_today(monkeypatch):
    import backend.collectors.trading_calendar as cal
    monkeypatch.setattr(cal, "trade_dates", lambda: {pd.Timestamp.today().strftime("%Y-%m-%d")})
    monkeypatch.setattr(cal, "is_trading_day", lambda d: True)
    monkeypatch.setattr("backend.engine.pipeline.last_trading_day",
                        lambda t: pd.Timestamp(t))


def test_intraday_generates_and_records(tmp_path, app_config, monkeypatch):
    """BUY 决策落 intraday_signals（不污染 signals 表），推送三态文案。"""
    _trading_today(monkeypatch)
    import backend.collectors.intraday as intr
    monkeypatch.setattr(intr, "estimate_intraday", lambda *a, **k: type(
        "E", (), {"estimated_change_pct": 1.23})())
    app_config.llm.debate_enabled = False
    db = Database(Path(app_config.db_path))
    _seed_db(app_config, db)

    pipe = _stub_pipeline(app_config, db, action="BUY", score=0.6)
    results = pipe.run_intraday()
    assert len(results) == 1 and results[0].action == "BUY"
    row = db.get_intraday_signals(pd.Timestamp.today().strftime("%Y-%m-%d"))[0]
    assert row["action"] == "BUY" and row["est_change_pct"] == pytest.approx(1.23)
    assert db.query("SELECT COUNT(*) n FROM signals")[0]["n"] == 0        # 正式表未污染
    assert pipe._sent and pipe._sent[0][0].action == "BUY"


def test_intraday_skip_when_done(tmp_path, app_config, monkeypatch):
    _trading_today(monkeypatch)
    app_config.llm.debate_enabled = False
    db = Database(Path(app_config.db_path))
    _seed_db(app_config, db)
    pipe = _stub_pipeline(app_config, db)
    pipe.run_intraday()
    sent_before = len(pipe._sent)
    pipe.run_intraday()                                                    # 二次：跳过
    assert len(pipe._sent) == sent_before
    assert db.last_run()["status"] == "already_done_intraday"
    pipe.run_intraday(force=True)                                          # 强制重新生成
    assert len(pipe._sent) == sent_before + 1


def test_intraday_non_trading_day(tmp_path, app_config, monkeypatch):
    import backend.collectors.trading_calendar as cal
    monkeypatch.setattr(cal, "trade_dates", lambda: set())
    db = Database(Path(app_config.db_path))
    pipe = _stub_pipeline(app_config, db)
    assert pipe.run_intraday() == []
    assert db.last_run()["status"] == "skipped_non_trading_day_intraday"


def test_intraday_guards_apply(tmp_path, app_config, monkeypatch):
    """守卫链在盘中同样生效：净值样本不足 → 数据守门压 HOLD。"""
    _trading_today(monkeypatch)
    import backend.collectors.intraday as intr
    monkeypatch.setattr(intr, "estimate_intraday", lambda *a, **k: type(
        "E", (), {"estimated_change_pct": 0.5})())
    app_config.llm.debate_enabled = False
    db = Database(Path(app_config.db_path))
    db.upsert_nav([(app_config.funds[0].code, d, 1.0, 1.0) for d in DAYS[:10]])  # <30 样本
    db.execute("INSERT OR REPLACE INTO fund_position (fund_code, position, shares, cost) "
               "VALUES (?, 0.2, 100, 90)", (app_config.funds[0].code,))
    pipe = _stub_pipeline(app_config, db, action="BUY", score=0.6)
    results = pipe.run_intraday()
    assert results[0].action == "HOLD"
    assert any(r.startswith("[data_guard]") for r in results[0].reasons)
    row = db.get_intraday_signals(pd.Timestamp.today().strftime("%Y-%m-%d"))[0]
    assert row["action"] == "HOLD"


def test_intraday_text_three_states():
    from backend.notify import format_intraday_text
    from backend.contracts import SignalModel
    buy = SignalModel(trade_date="2026-11-30", fund_code="110022", fund_name="A",
                      action="BUY", target_position=0.3, composite_score=0.5,
                      risk_passed=True, risk_summary="通过",
                      agents={"technical": AgentOutputModel(agent="technical", score=0.8,
                                                            summary="动量多头")})
    hold = SignalModel(trade_date="2026-11-30", fund_code="161725", fund_name="B",
                       action="HOLD", target_position=0.0, composite_score=0.1,
                       risk_passed=True, risk_summary="通过", agents={})
    text = format_intraday_text([buy, hold])
    assert "加仓 A" in text and "观望 B" in text
    assert "15:00 前下单" in text


import pytest  # noqa: E402
