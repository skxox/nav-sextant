"""因子失效监控测试：反向锯齿序列必触发 degraded、单边序列保持 ok（C 组）。"""
from __future__ import annotations

import math
from pathlib import Path

import pandas as pd

from backend.config import FundSpec, Settings
from backend.db import Database
from backend.engine.factor_monitor import factor_health

FUND = FundSpec(code="110022", name="测试基金", benchmark_index="000300")


def _seed(db: Database, navs: list[float], n_idx: int = 300) -> None:
    days = pd.bdate_range("2025-01-01", periods=max(len(navs), n_idx)).strftime("%Y-%m-%d").tolist()
    db.upsert_nav([(FUND.code, d, v, v) for d, v in zip(days, navs)])
    # 指数与净值同形（估值因子跟随，避免引入噪声）；PE 覆盖 240+ 行供估值因子检验
    db.executemany_safe(
        "INSERT OR REPLACE INTO index_daily (index_code, trade_date, close, pe) VALUES (?,?,?,?)",
        [("000300", d, c * 10, 15.0 + (i % 7) * 0.5) for i, (d, c) in enumerate(zip(days, navs * 30))][:n_idx])


def test_reversal_series_flags_degraded(tmp_path):
    """严格锯齿（+5%/−5% 交替）：动量预测反转，IC 应显著为负 → degraded。"""
    db = Database(tmp_path / "f.db")
    navs = []
    v = 1.0
    for i in range(320):
        v *= 1.05 if i % 2 == 0 else 0.95
        navs.append(v)
    _seed(db, navs)
    r = factor_health(db, [FUND], Settings())
    momentum = next(f for f in r["funds"][0]["factors"] if f["factor"] == "momentum")
    assert momentum["status"] in ("degraded", "watch"), momentum
    assert momentum["rank_ic"] < 0
    assert "反向" in r["verdict"] or "观察" in r["verdict"]
    assert r["degraded_total"] + r["watch_total"] >= 1


def test_trending_series_stays_ok(tmp_path):
    """稳定上涨序列：动量方向正确 → ok，无告警。"""
    db = Database(tmp_path / "f.db")
    navs = [1.0 * (1.004 ** i) * (1 + 0.004 * math.sin(i / 5)) for i in range(320)]
    _seed(db, navs)
    r = factor_health(db, [FUND], Settings())
    momentum = next(f for f in r["funds"][0]["factors"] if f["factor"] == "momentum")
    assert momentum["status"] == "ok", momentum
    assert r["degraded_total"] == 0 and r["watch_total"] == 0


def test_advice_depends_on_ic_weighting(tmp_path):
    """同一反向因子：IC 调权开/关给出不同处置建议。"""
    db = Database(tmp_path / "f.db")
    navs = []
    v = 1.0
    for i in range(320):
        v *= 1.05 if i % 2 == 0 else 0.95
        navs.append(v)
    _seed(db, navs)
    off = Settings(ic_weighting_enabled=False)
    on = Settings(ic_weighting_enabled=True)
    r_off = factor_health(db, [FUND], off)
    r_on = factor_health(db, [FUND], on)
    adv_off = r_off["funds"][0]["factors"][0]["advice"]
    adv_on = r_on["funds"][0]["factors"][0]["advice"]
    assert "未开启" in adv_off
    assert "自动" in adv_on


def test_insufficient_nav_no_crash(tmp_path):
    db = Database(tmp_path / "f.db")
    db.upsert_nav([(FUND.code, "2026-01-05", 1.0, 1.0)])  # 1 天
    r = factor_health(db, [FUND], Settings())
    assert r["funds"][0]["factors"] == []
    assert "无可检验因子" in r["verdict"]


def test_fund_filter(tmp_path):
    db = Database(tmp_path / "f.db")
    days = pd.bdate_range("2025-01-01", periods=160).strftime("%Y-%m-%d").tolist()
    navs = [1.0 * (1.004 ** i) for i in range(160)]
    db.upsert_nav([("110022", d, v, v) for d, v in zip(days, navs)])
    db.upsert_nav([("161725", d, v, v) for d, v in zip(days, navs)])
    r_all = factor_health(db, [FUND, FundSpec(code="161725", name="白酒", benchmark_index="000300")],
                          Settings())
    assert len(r_all["funds"]) == 2
    r_one = factor_health(db, [FUND, FundSpec(code="161725", name="白酒", benchmark_index="000300")],
                          Settings(), fund_code="161725")
    assert len(r_one["funds"]) == 1 and r_one["funds"][0]["fund_code"] == "161725"
