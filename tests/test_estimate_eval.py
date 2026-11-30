"""T-1 估算误差度量测试：离线重放口径 / 方向命中 / 判定门槛（ROADMAP A 组）。"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from backend.config import FundSpec
from backend.db import Database
from backend.engine.estimate_eval import evaluate_nav_estimate

FUND = FundSpec(code="110022", name="测试基金", benchmark_index="000300")


def _days(n: int, start: str = "2026-01-05") -> list[str]:
    return pd.bdate_range(start, periods=n).strftime("%Y-%m-%d").tolist()


def _seed_full(db: Database, days: list[str], navs: list[float],
               idx: list[float], weight: float) -> None:
    """净值 + 指数 + 单一重仓（合计权重=weight）。"""
    db.upsert_nav([(FUND.code, d, v, v) for d, v in zip(days, navs)])
    db.executemany_safe(
        "INSERT OR REPLACE INTO index_daily (index_code, trade_date, close) VALUES (?,?,?)",
        [("000300", d, c) for d, c in zip(days, idx)])
    db.executemany_safe(
        "INSERT OR REPLACE INTO fund_holdings (fund_code, report_date, stock_code, weight) VALUES (?,?,?,?)",
        [(FUND.code, days[0], "600519", weight)])


def test_perfect_proxy_zero_error_full_hit(tmp_path):
    """权重 100% 且基金完全跟随指数 → 误差恒 0、方向全命中。"""
    db = Database(tmp_path / "e.db")
    days = _days(30)
    idx = [1000 * (1 + 0.001 * (i % 5 - 2)) for i in range(30)]
    navs = [100 * (1 + 0.001 * (i % 5 - 2)) for i in range(30)]  # 同比例
    _seed_full(db, days, navs, idx, weight=100)
    r = evaluate_nav_estimate(db, [FUND], {"110022": "测试"}).to_dict()
    f = r["funds"][0]
    assert f["samples"] == 29
    assert f["holdings"]["mae_pp"] == pytest.approx(0.0, abs=0.01)
    assert f["holdings"]["direction_hit_rate"] == 1.0
    assert f["est_strategy"] == "holdings"          # 名称无「指数」→ 主动
    assert f["recommended"] == "holdings"           # 两策略同为 0，取首个
    assert "估算可信" in r["verdict"]


def test_half_weight_underestimates_bias(tmp_path):
    """权重 50% 且指数单边上涨 → 估算恒为官方一半，系统性低估约 0.5pp/日。"""
    db = Database(tmp_path / "e.db")
    days = _days(30)
    idx = [1000 * (1.01 ** i) for i in range(30)]
    navs = [100 * (1.01 ** i) for i in range(30)]  # 基金全跟指数
    _seed_full(db, days, navs, idx, weight=50)
    r = evaluate_nav_estimate(db, [FUND]).to_dict()
    f = r["funds"][0]
    assert f["holdings"]["bias_pp"] == pytest.approx(-0.5, abs=0.05)   # 每日低估 ~0.5pp
    assert f["holdings"]["mae_pp"] == pytest.approx(0.5, abs=0.05)
    assert f["benchmark"]["mae_pp"] == pytest.approx(0.0, abs=0.01)    # 全暴露精确
    assert f["holdings"]["direction_hit_rate"] == 1.0  # 方向仍全对
    assert f["est_strategy"] == "holdings" and f["recommended"] == "benchmark"
    assert "推荐与生效策略不同" in r["verdict"]
    assert "辅助参考" in r["verdict"]


def test_insufficient_samples(tmp_path):
    db = Database(tmp_path / "e.db")
    days = _days(10)
    _seed_full(db, days, [100.0] * 10, [1000.0] * 10, 100)
    r = evaluate_nav_estimate(db, [FUND]).to_dict()
    assert r["funds"][0]["samples"] == 9
    assert "样本不足" in r["verdict"]


def test_holdings_lag_skipped(tmp_path):
    """持仓报告晚于多数净值日 → 之前的日期跳过，不进样本。"""
    db = Database(tmp_path / "e.db")
    days = _days(30)
    db.upsert_nav([(FUND.code, d, 100.0, 100.0) for d in days])
    db.executemany_safe(
        "INSERT OR REPLACE INTO index_daily (index_code, trade_date, close) VALUES (?,?,?)",
        [("000300", d, 1000.0) for d in days])
    db.executemany_safe(
        "INSERT OR REPLACE INTO fund_holdings (fund_code, report_date, stock_code, weight) VALUES (?,?,?,?)",
        [(FUND.code, days[25], "600519", 55)])  # 报告比多数净值日晚
    r = evaluate_nav_estimate(db, [FUND]).to_dict()
    assert r["funds"][0]["samples"] == 5     # 只有 days[25..29] 有可用持仓


def test_two_funds_pooled_and_filter(tmp_path):
    db = Database(tmp_path / "e.db")
    days = _days(30)
    for i, d in enumerate(days):
        db.upsert_nav([("110022", d, 100 + i * 0.1, 100 + i * 0.1),
                       ("161725", d, 50 + i * 0.05, 50 + i * 0.05)])
    db.executemany_safe(
        "INSERT OR REPLACE INTO index_daily (index_code, trade_date, close) VALUES (?,?,?)",
        [("000300", d, 1000 + i * 2) for i, d in enumerate(days)])
    db.executemany_safe(
        "INSERT OR REPLACE INTO fund_holdings (fund_code, report_date, stock_code, weight) VALUES (?,?,?,?)",
        [(c, days[0], "600519", 100) for c in ("110022", "161725")])
    funds = [FUND, FundSpec(code="161725", name="白酒", benchmark_index="000300")]
    r = evaluate_nav_estimate(db, funds).to_dict()
    assert len(r["funds"]) == 2
    assert r["pooled"]["holdings"]["mae_pp"] is not None
    assert r["pooled"]["effective"]["mae_pp"] is not None
    only_a = evaluate_nav_estimate(db, funds, fund_code="110022").to_dict()
    assert len(only_a["funds"]) == 1 and only_a["funds"][0]["fund_code"] == "110022"
