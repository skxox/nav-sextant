"""今日待办测试：未处理操作汇总 / 迟到标记 / 待确认 / 新鲜度告警（ROADMAP E 组）。"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from backend.db import Database
from backend.engine.executions import record_execution
from backend.engine.todo import build_todo


def _days(start: str, n: int) -> list[str]:
    return pd.bdate_range(start, periods=n).strftime("%Y-%m-%d").tolist()


def _seed_signal(db: Database, code: str, day: str, action: str, target: float = 0.3,
                 risk: bool = True) -> None:
    db.save_signal({
        "trade_date": day, "fund_code": code, "action": action,
        "target_position": target, "composite_score": 0.4,
        "score_technical": 0.8, "score_valuation": 0.1,
        "score_sentiment": 0.1, "score_risk": 0.1,
        "reasons_json": json.dumps(["[technical] 动量多头"]), "risk_checks_json":
            json.dumps([{"name": "现金缓冲", "passed": risk, "detail": "ok" if risk else "现金不足"}]),
    })
    db.save_agent_log({
        "trade_date": day, "fund_code": code, "agent": "technical",
        "score": 0.8, "direction": action, "confidence": 0.9,
        "summary": "动量多头：5/20 日均线金叉；量能配合",
        "fallback_used": 0, "detail_json": "{}", "data_quality": 1.0,
    })


TDAYS = _days("2026-11-02", 20)  # 11-02(一) 起的交易日


def _t() -> set[str]:
    return set(TDAYS)


def test_open_item_with_action_params(tmp_path):
    """未处理的 BUY → 待办，带操作参数与理由（与推送同源）。"""
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[9], "BUY", target=0.3)   # 最新信号 T
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:10]])
    db.execute("INSERT OR REPLACE INTO fund_position (fund_code, position, shares, cost) "
               "VALUES ('110022', 0.15, 1000, 2900)")

    r = build_todo(db, {"110022": "沪深300"}, trading_days=_t(), today=TDAYS[10])
    assert r["signal_date"] == TDAYS[9]
    assert len(r["open"]) == 1 and not r["done"] and not r["blocked"]
    it = r["open"][0]["item"]
    assert it["action"] == "BUY" and it["target_position"] == 0.3
    assert it["current_position"] == 0.15 and it["delta"] == 0.15
    assert it["reason"].startswith("技术面：")
    assert r["open"][0]["exec_status"] is None
    assert r["open"][0]["age_days"] == 1
    assert "1 项待操作" in r["summary"]


def test_age_zero_when_signal_is_today(tmp_path):
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[10], "BUY")
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:10]])
    r = build_todo(db, {"110022": "沪深300"}, trading_days=_t(), today=TDAYS[10])
    assert r["open"][0]["age_days"] == 0


def test_executed_and_skipped_move_to_done(tmp_path):
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[9], "BUY")
    _seed_signal(db, "161725", TDAYS[9], "SELL", target=0.0)
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:10]])
    db.upsert_nav([("161725", d, 2.0, 2.0) for d in TDAYS[:10]])
    record_execution(db, "110022", TDAYS[10], "BUY", signal_date=TDAYS[9], amount=5000)
    record_execution(db, "161725", TDAYS[10], "SKIP", signal_date=TDAYS[9], note="观望")

    r = build_todo(db, {"110022": "A", "161725": "B"}, trading_days=_t(), today=TDAYS[10])
    assert r["open"] == [] and len(r["done"]) == 2
    statuses = sorted(d["exec_status"] for d in r["done"])
    assert statuses == ["BUY", "SKIP"]
    assert "已处理 2（执行 1 · 跳过 1）" in r["summary"]


def test_blocked_signals_listed_not_opened(tmp_path):
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[9], "BUY", risk=False)  # 风控拦截
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:10]])
    r = build_todo(db, {"110022": "A"}, trading_days=_t(), today=TDAYS[10])
    assert r["open"] == [] and len(r["blocked"]) == 1
    assert r["blocked"][0]["risk_summary"]


def test_pending_confirmations_listed(tmp_path):
    """执行记录净值未发布 → 待确认列表 + 汇总提及。"""
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[9], "BUY")
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:10]])  # 执行日无净值
    record_execution(db, "110022", TDAYS[10], "BUY", signal_date=TDAYS[9], amount=5000)

    r = build_todo(db, {"110022": "A"}, trading_days=_t(), today=TDAYS[10])
    assert len(r["pending_confirmations"]) == 1
    assert r["pending_confirmations"][0]["amount"] == 5000
    assert "待净值确认" in r["summary"]


def test_stale_signal_warning(tmp_path):
    """最新信号落后 >1 个交易日 → 新鲜度告警（调度/数据中断）。"""
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[5], "HOLD")   # 5 个交易日前
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:6]])
    r = build_todo(db, {"110022": "A"}, trading_days=_t(), today=TDAYS[10])
    assert r["signal_stale"] and r["stale_lag_days"] == 5
    assert r["open"] == [] and r["summary"] == "今日无待办操作"


def test_fresh_hold_only_no_todo(tmp_path):
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[10], "HOLD")
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:10]])
    r = build_todo(db, {"110022": "A"}, trading_days=_t(), today=TDAYS[10])
    assert not r["signal_stale"] and r["open"] == []
    assert r["summary"] == "今日无待办操作"


def test_no_signals_at_all(tmp_path):
    r = build_todo(Database(tmp_path / "todo.db"), {}, trading_days=_t(), today=TDAYS[10])
    assert r["signal_date"] is None and r["stale_lag_days"] is None
    assert not r["signal_stale"] and r["open"] == []


def test_latest_signal_per_fund_only(tmp_path):
    """待办只看各基金最新信号：旧的未处理信号不再出现在待办。"""
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[5], "BUY")    # 上周信号（已被更新取代）
    _seed_signal(db, "110022", TDAYS[10], "BUY")
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:10]])
    r = build_todo(db, {"110022": "A"}, trading_days=_t(), today=TDAYS[10])
    assert len(r["open"]) == 1 and r["open"][0]["item"]["signal_date"] == TDAYS[10]


def test_hold_pass_not_marked_blocked(tmp_path):
    """HOLD 且风控通过 → 观望态：既不进待办也不进拦截（回归：曾误标为拦截）。"""
    db = Database(tmp_path / "todo.db")
    _seed_signal(db, "110022", TDAYS[10], "HOLD")
    db.upsert_nav([("110022", d, 1.0, 1.0) for d in TDAYS[:10]])
    r = build_todo(db, {"110022": "A"}, trading_days=_t(), today=TDAYS[10])
    assert r["open"] == [] and r["blocked"] == []
