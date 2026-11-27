"""账户核算测试：摊薄成本 / 已实现与浮动 / 分红 / XIRR / 归因 / 对账（ROADMAP A 组）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.db import Database
from backend.engine.account import DividendError, _xirr, account_report, record_dividend
from backend.engine.executions import ExecutionError, record_execution

DAYS = [f"2026-06-{d:02d}" for d in range(1, 11)]


def _seed_nav(db: Database, code: str, navs: list[float]) -> None:
    db.upsert_nav([(code, d, v, v) for d, v in zip(DAYS, navs)])


# ---------- 分红登记 ----------

def test_dividend_validation(tmp_path):
    db = Database(tmp_path / "a.db")
    with pytest.raises(DividendError, match="type"):
        record_dividend(db, "110022", "2026-06-01", "split", 100)
    with pytest.raises(DividendError, match="event_date"):
        record_dividend(db, "110022", "2026/06/01", "cash", 100)
    with pytest.raises(DividendError, match="大于 0"):
        record_dividend(db, "110022", "2026-06-01", "cash", 0)
    with pytest.raises(DividendError, match="份额"):
        record_dividend(db, "110022", "2026-06-01", "reinvest", 0, 0)


def test_dividend_resign_overwrites(tmp_path):
    """同 (基金, 日期, 类型) 重登记为改写（REPLACE 换新 id），不产生重复行。"""
    db = Database(tmp_path / "a.db")
    record_dividend(db, "110022", "2026-06-01", "cash", 100)
    i2 = record_dividend(db, "110022", "2026-06-01", "cash", 150)
    rows = db.query("SELECT id, cash_amount FROM fund_dividends")
    assert len(rows) == 1 and rows[0]["cash_amount"] == 150 and rows[0]["id"] == i2
    from backend.engine.account import delete_dividend
    assert delete_dividend(db, i2) and not db.query("SELECT 1 FROM fund_dividends")


# ---------- 摊薄成本推演 ----------

def test_cost_with_buy_fee_and_sell_realization(tmp_path):
    """申购外扣：份额=(金额−费)/净值；赎回按平均成本结转已实现盈亏。"""
    db = Database(tmp_path / "a.db")
    _seed_nav(db, "110022", [1.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0])
    _seed_signal(db, db, "110022", DAYS[0], "BUY")
    record_execution(db, "110022", DAYS[0], "BUY", signal_date=DAYS[0],
                     amount=1000, nav=1.0, fee=10)     # 份额 990，现金成本 1000
    record_execution(db, "110022", DAYS[3], "SELL", amount=1000, nav=2.0, fee=5)
    # 赎回份额 500，平均成本 1000/990≈1.0101，已实现 = 995 − 500×1.0101 ≈ 489.90

    r = account_report(db, {"110022": "沪深300"})
    f = r["funds"][0]
    assert f["shares"] == pytest.approx(490.0)
    assert f["cost_total"] == pytest.approx(1000 - (1000 / 990) * 500, abs=0.01)
    assert f["realized_pnl"] == pytest.approx(995 - (1000 / 990) * 500, abs=0.01)
    assert f["fees_paid"] == 15.0
    assert f["market_value"] == pytest.approx(490 * 2.0)
    assert f["unrealized_pnl"] == pytest.approx(980 - f["cost_total"], rel=1e-6)
    assert f["total_pnl"] == pytest.approx(f["realized_pnl"] + f["unrealized_pnl"])
    assert r["totals"]["fees_paid"] == 15.0


def _seed_signal(db: Database, _db: Database, code: str, day: str, action: str) -> None:
    db.save_signal({
        "trade_date": day, "fund_code": code, "action": action,
        "target_position": 0.3, "composite_score": 0.4,
        "score_technical": 0.1, "score_valuation": 0.1,
        "score_sentiment": 0.1, "score_risk": 0.1,
        "reasons_json": "[]", "risk_checks_json": "[]",
    })


def test_dividends_in_account(tmp_path):
    """现金分红回冲成本（可为零）；再投只加份额不加成本。"""
    db = Database(tmp_path / "a.db")
    _seed_nav(db, "110022", [1.0] * 10)
    _seed_signal(db, db, "110022", DAYS[0], "BUY")
    record_execution(db, "110022", DAYS[0], "BUY", signal_date=DAYS[0],
                     amount=1000, nav=1.0, fee=0)
    record_dividend(db, "110022", DAYS[2], "cash", cash_amount=200, nav=1.0)
    record_dividend(db, "110022", DAYS[4], "reinvest", shares=100, nav=1.0)

    r = account_report(db)
    f = r["funds"][0]
    assert f["shares"] == pytest.approx(1100.0)
    assert f["cost_total"] == pytest.approx(800.0)     # 1000 − 200 现金分红回冲
    assert f["dividends_cash"] == pytest.approx(200.0)
    assert f["avg_cost"] == pytest.approx(800 / 1100, abs=1e-3)


def test_full_exit_and_negative_cost(tmp_path):
    """清仓后 shares=0；盈利回本后成本可为 0 下限。"""
    db = Database(tmp_path / "a.db")
    _seed_nav(db, "110022", [1.0, 1.0, 3.0, 3.0] + [3.0] * 6)
    _seed_signal(db, db, "110022", DAYS[0], "BUY")
    record_execution(db, "110022", DAYS[0], "BUY", signal_date=DAYS[0],
                     amount=1000, nav=1.0, fee=0)
    record_execution(db, "110022", DAYS[2], "SELL", amount=3000, nav=3.0, fee=0)
    record_dividend(db, "110022", DAYS[3], "cash", cash_amount=50)

    r = account_report(db)
    f = r["funds"][0]
    assert f["shares"] == 0.0 and f["market_value"] == 0.0
    assert f["realized_pnl"] == pytest.approx(2000.0)
    assert f["dividends_cash"] == pytest.approx(50.0)  # 空仓后分红照记（现金口径）


# ---------- XIRR ----------

def test_xirr_known_answer_one_year():
    """年初投 1 万、年末值 1.1 万 → XIRR ≈ 10%。"""
    r = _xirr([("2026-01-01", -10000)], 11000, "2027-01-01")
    assert r is not None and r == pytest.approx(0.10, abs=1e-3)


def test_xirr_no_solution_returns_none():
    assert _xirr([("2026-01-01", 100)], 0, "2026-06-01") is None  # 纯流入无解


def test_xirr_half_year_double():
    """半年翻倍 → 年化 ≈ 300% 附近（(2)^2−1=3）。"""
    r = _xirr([("2026-01-01", -10000)], 20000, "2026-07-01")
    assert r is not None and r == pytest.approx(3.0, rel=0.05)


# ---------- 归因与对账 ----------

def test_attribution_vs_buyhold(tmp_path):
    """基金涨幅与持有年化（≥30 天才给）可算；XIRR 为金额加权年化口径。"""
    import pandas as pd
    db = Database(tmp_path / "a.db")
    days = pd.bdate_range("2026-01-05", periods=40).strftime("%Y-%m-%d").tolist()
    db.upsert_nav([("110022", d, 1.0 if i == 0 else 1.2, 1.0 if i == 0 else 1.2)
                   for i, d in enumerate(days)])
    _seed_signal(db, db, "110022", days[0], "BUY")
    record_execution(db, "110022", days[0], "BUY", signal_date=days[0],
                     amount=1000, nav=1.0, fee=0)
    r = account_report(db)
    f = r["funds"][0]
    assert f["fund_growth_pct"] == pytest.approx(20.0)
    assert f["xirr"] is not None and f["xirr"] > 1.0   # 20%/2.5月 年化 >100%
    assert f["hold_annualized_pct"] is not None and f["hold_annualized_pct"] > 100


def test_manual_shares_drift_reported(tmp_path):
    db = Database(tmp_path / "a.db")
    _seed_nav(db, "110022", [1.0] * 10)
    _seed_signal(db, db, "110022", DAYS[0], "BUY")
    record_execution(db, "110022", DAYS[0], "BUY", signal_date=DAYS[0],
                     amount=1000, nav=1.0, fee=0)
    db.execute("INSERT OR REPLACE INTO fund_position (fund_code, position, shares, cost) "
               "VALUES ('110022', 0.5, 1200, 1000)")   # 手工录入 1200 vs 流水 1000
    r = account_report(db)
    f = r["funds"][0]
    assert f["manual_shares"] == 1200.0
    assert f["shares_drift"] == pytest.approx(1 / 6, abs=0.01)


def test_fee_validation(tmp_path):
    db = Database(tmp_path / "a.db")
    _seed_signal(db, db, "110022", DAYS[0], "BUY")
    with pytest.raises(ExecutionError, match="手续费"):
        record_execution(db, "110022", DAYS[1], "BUY", signal_date=DAYS[0],
                         amount=100, fee=-1)


def test_no_flow_funds_excluded(tmp_path):
    db = Database(tmp_path / "a.db")
    _seed_nav(db, "110022", [1.0] * 10)
    db.execute("INSERT OR REPLACE INTO fund_position (fund_code, position, shares, cost) "
               "VALUES ('110022', 0.5, 1000, 900)")   # 只有手工持仓，无流水
    r = account_report(db)
    assert r["funds"] == [] and not r["has_flow"]
