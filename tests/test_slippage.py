"""执行滑点跟踪测试：方向化滑点 / 汇总与分组 / 排除规则 / 结论（ROADMAP E 组）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.db import Database
from backend.engine.executions import record_execution
from backend.engine.slippage import slippage_report


def _seed(db: Database, code: str, navs: list[float], days: list[str]) -> None:
    db.upsert_nav([(code, d, v, v) for d, v in zip(days, navs)])


def _signal(db: Database, code: str, day: str, action: str) -> None:
    db.save_signal({
        "trade_date": day, "fund_code": code, "action": action,
        "target_position": 0.3, "composite_score": 0.4,
        "score_technical": 0.1, "score_valuation": 0.1,
        "score_sentiment": 0.1, "score_risk": 0.1,
        "reasons_json": "[]", "risk_checks_json": "[]",
    })


DAYS = [f"2026-06-{d:02d}" for d in range(1, 11)]  # 10 个连续自然日充当交易日


def test_directional_slippage_buy_and_sell(tmp_path):
    """BUY 次日涨 → 滑点为正（买贵）；SELL 次日涨 → 滑点为负（反而卖更高）。"""
    db = Database(tmp_path / "s.db")
    navs = [1.000, 1.001, 1.002, 1.003, 1.004, 1.005, 1.006, 1.007, 1.008, 1.009]
    _seed(db, "110022", navs, DAYS)
    _signal(db, "110022", DAYS[2], "BUY")     # ref 1.002
    record_execution(db, "110022", DAYS[3], "BUY", signal_date=DAYS[2], amount=1000)  # fill 1.003
    _signal(db, "110022", DAYS[5], "SELL")    # ref 1.005
    record_execution(db, "110022", DAYS[6], "SELL", signal_date=DAYS[5], amount=1000)  # fill 1.006

    r = slippage_report(db, fund_names={"110022": "沪深300"})
    assert r["stats"]["n"] == 2
    slips = {rec["action"]: rec["slippage_pct"] for rec in r["records"]}
    assert slips["BUY"] == pytest.approx((1.003 / 1.002 - 1) * 100, abs=1e-3)     # ≈ +0.10 劣化
    assert slips["SELL"] == pytest.approx(-(1.006 / 1.005 - 1) * 100, abs=1e-3)   # ≈ -0.10 有利
    assert all(rec["lag_days"] == 1 for rec in r["records"])
    assert r["records"][0]["fund_name"] == "沪深300"


def test_exclusion_rules(tmp_path):
    """SKIP / 人工操作 / 净值待确认 / 无信号日净值 → 各自排除并计数。"""
    db = Database(tmp_path / "s.db")
    _seed(db, "110022", [1.0] * 9, DAYS[:5] + DAYS[6:])  # DAYS[5] 净值缺口
    _signal(db, "110022", DAYS[0], "BUY")
    _signal(db, "110022", DAYS[1], "SELL")
    record_execution(db, "110022", DAYS[1], "SKIP", signal_date=DAYS[0])
    record_execution(db, "110022", DAYS[2], "BUY", amount=500)                    # 人工无信号
    record_execution(db, "110022", DAYS[5], "BUY", signal_date=DAYS[1], amount=500)  # 执行日无净值
    _signal(db, "110022", "2026-05-31", "BUY")                                    # 信号日无净值
    record_execution(db, "110022", DAYS[3], "BUY", signal_date="2026-05-31", amount=500)

    r = slippage_report(db)
    assert r["stats"]["n"] == 0
    assert r["excluded"] == {"pending": 1, "manual": 1, "skip": 1, "no_ref": 1}
    assert "暂无可统计" in r["verdict"]


def test_aggregate_and_by_fund(tmp_path):
    db = Database(tmp_path / "s.db")
    _seed(db, "110022", [1.0, 1.0, 1.02, 1.02, 1.0404] + [1.0404] * 5, DAYS)
    _seed(db, "161725", [2.0, 2.0, 1.96, 1.96] + [1.96] * 6, DAYS)
    for sig_day, exec_day in ((DAYS[0], DAYS[2]), (DAYS[1], DAYS[3]), (DAYS[2], DAYS[4])):
        _signal(db, "110022", sig_day, "BUY")
        record_execution(db, "110022", exec_day, "BUY", signal_date=sig_day, amount=100)
    for sig_day, exec_day in ((DAYS[0], DAYS[2]), (DAYS[1], DAYS[3])):
        _signal(db, "161725", sig_day, "SELL")
        record_execution(db, "161725", exec_day, "SELL", signal_date=sig_day, amount=100)

    r = slippage_report(db, fund_names={"110022": "A", "161725": "B"})
    assert r["stats"]["n"] == 5
    assert r["stats"]["avg_slippage_pct"] == pytest.approx(2.0, abs=0.01)
    assert r["stats"]["adverse_rate"] == 1.0               # 全部劣化
    assert r["stats"]["avg_lag_days"] == 2.0               # 信号日 → +2 日执行
    assert [(f["fund_code"], f["n"]) for f in r["by_fund"]] == [("110022", 3), ("161725", 2)]
    assert "执行劣化偏高" in r["verdict"]


def test_mixed_and_median(tmp_path):
    """有利/劣化混合：中位数、不利占比与「成本可控」分支。"""
    db = Database(tmp_path / "s.db")
    _seed(db, "110022", [1.0, 1.0, 0.98, 0.98, 0.98, 1.0, 1.0], DAYS[:7])
    plan = [(DAYS[0], DAYS[2]), (DAYS[1], DAYS[3]), (DAYS[2], DAYS[4]),
            (DAYS[4], DAYS[5]), (DAYS[3], DAYS[6])]
    for sig_day, exec_day in plan:
        _signal(db, "110022", sig_day, "BUY")
        record_execution(db, "110022", exec_day, "BUY", signal_date=sig_day, amount=100)

    r = slippage_report(db)
    slips = [-2.0, -2.0, 0.0, 2.041, 2.041]                # 依 nav 序列推得
    assert r["stats"]["n"] == 5
    assert r["stats"]["avg_slippage_pct"] == pytest.approx(sum(slips) / 5, abs=0.01)
    assert r["stats"]["median_slippage_pct"] == 0.0
    assert r["stats"]["adverse_rate"] == 0.4
    assert "执行成本可控" in r["verdict"]


def test_verdict_insufficient_and_fund_filter(tmp_path):
    db = Database(tmp_path / "s.db")
    _seed(db, "110022", [1.0, 1.0, 1.01], DAYS[:3])
    _seed(db, "161725", [2.0, 2.0, 2.01], DAYS[:3])
    for code in ("110022", "161725"):
        _signal(db, code, DAYS[0], "BUY")
        record_execution(db, code, DAYS[2], "BUY", signal_date=DAYS[0], amount=100)
    r = slippage_report(db)
    assert "样本不足" in r["verdict"]                      # 2 < 5
    only_a = slippage_report(db, fund_code="110022")
    assert only_a["stats"]["n"] == 1 and only_a["by_fund"][0]["fund_code"] == "110022"


def test_lag_longer_than_one_day(tmp_path):
    db = Database(tmp_path / "s.db")
    _seed(db, "110022", [1.0 + i * 0.001 for i in range(8)], DAYS[:8])
    _signal(db, "110022", DAYS[0], "BUY")
    record_execution(db, "110022", DAYS[5], "BUY", signal_date=DAYS[0], amount=100)  # 迟到 5 日
    r = slippage_report(db)
    assert r["records"][0]["lag_days"] == 5
    assert r["stats"]["avg_lag_days"] == 5.0
