"""预测概率化校准测试：Brier/单调性/判定门槛（C 组）。"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from backend.db import Database
from backend.engine.calibration import calibration_report

DAYS = pd.bdate_range("2026-01-01", periods=60).strftime("%Y-%m-%d").tolist()


def _seed(db: Database, code: str, navs: list[float]) -> None:
    db.upsert_nav([(code, d, v, v) for d, v in zip(DAYS, navs)])


def _signal(db: Database, code: str, day: str, score: float) -> None:
    db.save_signal({
        "trade_date": day, "fund_code": code, "action": "BUY" if score > 0.25 else "HOLD",
        "target_position": 0.3, "composite_score": score,
        "score_technical": score, "score_valuation": 0.0,
        "score_sentiment": 0.0, "score_risk": 0.0,
        "reasons_json": "[]", "risk_checks_json": "[]",
    })


def test_perfectly_calibrated_scores(tmp_path):
    """score 完美预测涨跌（高分全涨、低分全跌）→ Brier 低、分桶单调、判定可用。"""
    db = Database(tmp_path / "c.db")
    # nav 阶梯：先涨后跌各 30 天 → 高分日命中上涨、低分日命中下跌
    navs = [1.0 * (1.01 ** i) for i in range(30)] + [1.34 * (0.99 ** i) for i in range(30)]
    _seed(db, "110022", navs)
    for i in range(0, 58, 2):
        score = 0.9 if i < 25 else -0.9
        _signal(db, "110022", DAYS[i], score)
    r = calibration_report(db, horizon=3)
    assert r["n"] >= 20
    assert r["brier"] < r["brier_baseline"]
    assert r["monotonic"] is True
    assert r["brier_skill"] > 0.05
    assert "粗校准" in r["verdict"]


def test_anti_predictive_scores(tmp_path):
    """score 与涨跌完全反相关 → Brier 劣于盲猜、单调性破坏 → 不可当概率用。"""
    db = Database(tmp_path / "c.db")
    navs = [1.0 * (1.01 ** i) for i in range(30)] + [1.34 * (0.99 ** i) for i in range(30)]
    _seed(db, "110022", navs)
    for i in range(0, 58, 2):
        _signal(db, "110022", DAYS[i], -0.9 if i < 25 else 0.9)  # 反着给
    r = calibration_report(db, horizon=3)
    assert r["brier"] > r["brier_baseline"]
    assert r["brier_skill"] < 0
    assert "不能当概率" in r["verdict"]


def test_insufficient_samples(tmp_path):
    db = Database(tmp_path / "c.db")
    _seed(db, "110022", [1.0 * (1.01 ** i) for i in range(20)])
    for i in range(0, 15, 2):
        _signal(db, "110022", DAYS[i], 0.5)
    r = calibration_report(db, horizon=3)
    assert r["n"] < 20 and "样本不足" in r["verdict"]
    # 统计照常展示（供观察），只是结论不下判
    assert r["brier"] is not None and r["buckets"] is not None


def test_empty_db(tmp_path):
    r = calibration_report(Database(tmp_path / "c.db"))
    assert r["n"] == 0 and "样本不足" in r["verdict"]
    assert all(b["n"] == 0 for b in r["buckets"])


def test_json_serializable_no_nan(tmp_path):
    db = Database(tmp_path / "c.db")
    _seed(db, "110022", [1.0 * (1.01 ** i) for i in range(40)])
    for i in range(0, 38, 2):
        _signal(db, "110022", DAYS[i], 0.6)
    r = calibration_report(db, horizon=3)
    json.dumps(r, allow_nan=False)  # 与 FastAPI 同约束：不得含 NaN/Inf
