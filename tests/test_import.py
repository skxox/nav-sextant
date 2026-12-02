"""截图/文本导入测试：交易记录解析 / 防重 / 视觉分流（E 组·导入扩展）。"""
from __future__ import annotations

import json
from unittest.mock import patch

from backend.api.app import _parse_position_lines, import_image
from backend.engine.executions import _import_trades, _parse_trade_lines
from backend.db import Database


# ---------- 交易行解析 ----------

def test_parse_trade_lines_basic():
    text = """110022 2026-05-10 买入 10000 15
110022 2026-06-01 卖出 5000
161725 2026/07/15 申购 20000"""
    rows, skipped = _parse_trade_lines(text)
    assert skipped == []
    assert rows[0] == {"fund_code": "110022", "exec_date": "2026-05-10",
                       "action": "BUY", "amount": 10000.0, "fee": 15.0}
    assert rows[1]["action"] == "SELL" and rows[1]["fee"] == 0.0
    assert rows[2]["exec_date"] == "2026-07-15" and rows[2]["amount"] == 20000.0


def test_parse_trade_lines_skip_and_aliases():
    text = """# 注释
161725 2026-07-15 赎回 3000
100022 2026-08-01 BUY 800
110022 无日期 买入 100
110022 2026-09-09 买入 0"""
    rows, skipped = _parse_trade_lines(text)
    assert len(rows) == 2
    assert rows[0]["action"] == "SELL"          # 赎回 → SELL
    assert rows[1]["action"] == "BUY"           # 英文别名
    assert len(skipped) == 2                    # 无日期 / 金额为 0


# ---------- 写入与防重 ----------

def _db(tmp_path):
    from backend.db import Database
    return Database(tmp_path / "i.db")


def test_import_trades_dedup(tmp_path):
    db = _db(tmp_path)
    db.upsert_nav([("110022", "2026-05-10", 2.0, 2.0)])
    rows = [{"fund_code": "110022", "exec_date": "2026-05-10",
             "action": "BUY", "amount": 1000.0, "fee": 5.0}]
    resolved, skipped, dup = _import_trades(db, rows)
    assert len(resolved) == 1 and dup == 0
    assert resolved[0]["nav"] == 2.0 and resolved[0]["status"] == "confirmed"
    assert resolved[0]["shares"] == (1000 - 5) / 2          # 申购外扣口径

    resolved2, _, dup2 = _import_trades(db, rows)           # 同一笔再导：去重
    assert resolved2 == [] and dup2 == 1


def test_import_trades_amount_differs_not_dup(tmp_path):
    db = _db(tmp_path)
    rows = [{"fund_code": "110022", "exec_date": "2026-05-10", "action": "BUY",
             "amount": 1000.0, "fee": 0.0}]
    _import_trades(db, rows)
    rows2 = [dict(rows[0], amount=2000.0)]
    resolved, _, dup = _import_trades(db, rows2)
    assert dup == 0 and len(resolved) == 1


def test_import_trades_execution_error_to_skipped(tmp_path):
    db = _db(tmp_path)
    rows = [{"fund_code": "110022", "exec_date": "2026-13-99", "action": "BUY",
             "amount": -5, "fee": 0.0}]                      # 非法日期/金额 → 记录层报错
    resolved, skipped, dup = _import_trades(db, rows)
    assert resolved == [] and dup == 0 and skipped


# ---------- 视觉导入分流 ----------

def test_image_import_trades_branch(tmp_path, monkeypatch):
    """vision 返回 trades 类型 → 写决策日志（需 cfg 有 vision_model）。"""
    rows_payload = {"type": "trades", "rows": [
        {"fund_code": "110022", "date": "2026-05-10", "action": "买入",
         "amount": 10000, "fee": 15}]}
    db = Database(tmp_path / "img.db")
    db.upsert_nav([("110022", "2026-05-10", 2.0, 2.0)])

    class FakeClient:
        def __init__(self, cfg):
            pass

        def chat_vision(self, prompt, mime, b64):
            return json.dumps(rows_payload, ensure_ascii=False)

    import backend.llm.client as lc
    monkeypatch.setattr(lc, "LLMClient", FakeClient)
    import backend.api.app as app_mod
    from backend.config import AppConfig, FundSpec, LLMSettings, Settings
    cfg = AppConfig(funds=[FundSpec(code="110022", name="测试", benchmark_index="000300")],
                    settings=Settings(),
                    llm=LLMSettings(model="m", api_key="k", vision_model="vision-x"),
                    db_path=tmp_path / "real.db")
    monkeypatch.setattr(app_mod, "get_cfg", lambda: cfg)
    monkeypatch.setattr(app_mod, "db", db)

    class FakeUpload:
        async def read(self):
            return b"png"

        content_type = "image/png"

    result = __import__("asyncio").run(app_mod.import_image(file=FakeUpload()))
    assert result["type"] == "trades"
    assert result["imported"][0]["nav"] == 2.0
    assert result["duplicates"] == 0
    assert db.query("SELECT COUNT(*) n FROM executions")[0]["n"] == 1


def test_image_import_legacy_positions_array(tmp_path, monkeypatch):
    db = Database(tmp_path / "img.db")

    class FakeClient:
        def __init__(self, cfg):
            pass

        def chat_vision(self, prompt, mime, b64):
            return json.dumps([{"fund_code": "110022", "position": 0.4,
                                "shares": 1000, "cost": 2.8}], ensure_ascii=False)

    import backend.llm.client as lc
    monkeypatch.setattr(lc, "LLMClient", FakeClient)
    import backend.api.app as app_mod
    from backend.config import AppConfig, FundSpec, LLMSettings, Settings
    cfg = AppConfig(funds=[FundSpec(code="110022", name="测试", benchmark_index="000300")],
                    settings=Settings(),
                    llm=LLMSettings(model="m", api_key="k", vision_model="vision-x"),
                    db_path=tmp_path / "real.db")
    monkeypatch.setattr(app_mod, "get_cfg", lambda: cfg)
    monkeypatch.setattr(app_mod, "db", db)

    class FakeUpload:
        async def read(self):
            return b"png"

        content_type = "image/png"

    result = __import__("asyncio").run(app_mod.import_image(file=FakeUpload()))
    assert result["type"] == "positions"
    assert result["imported"][0]["fund_code"] == "110022"


def test_position_parser_still_works():
    imported, skipped = _parse_position_lines("110022 0.35 1200 2.85")
    assert imported == [{"fund_code": "110022", "position": 0.35, "shares": 1200.0, "cost": 2.85}]
    assert skipped == []
