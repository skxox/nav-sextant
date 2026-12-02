"""对账单文件导入测试：编码嗅探 / 列映射 / 名称解析 / 分红分流 / 去重（E 组）。"""
from __future__ import annotations

import asyncio
import json

from backend.db import Database
from backend.engine.statement import parse_statement

CSV_UTF8 = """交易日期,业务名称,交易金额,手续费,基金代码
2026-05-10,申购,10000,15,110022
2026-06-01,赎回,5000,0,110022
2026-07-01,现金分红,120,0,110022
2026-08-01,红利再投资,88,0,110022
2026-09-01,定期定额,6000,9,110022"""

CSV_GBK = "交易日期,操作,金额,基金名称\n2026-05-10,买入,8000,沪深300指数\n2026-06-10,卖出,2000,沪深300指数\n".encode("gbk")


def _db(tmp_path):
    return Database(tmp_path / "s.db")


def test_utf8_basic_mapping(tmp_path):
    db = _db(tmp_path)
    r = parse_statement(db, CSV_UTF8.encode("utf-8"), "a.csv")
    assert r["total"] == 5
    assert len(r["trades"]) == 3          # 申购/赎回/定期定额(=申购)
    assert r["trades"][0] == {"fund_code": "110022", "exec_date": "2026-05-10",
                              "action": "BUY", "amount": 10000.0, "fee": 15.0}
    assert r["trades"][2]["action"] == "BUY" and r["trades"][2]["amount"] == 6000.0
    assert len(r["dividends"]) == 1 and r["dividends"][0]["cash_amount"] == 120.0
    assert any("红利再投" in s or "暂不支持" in s for s in r["skipped"])
    assert r["columns"]["code"] == "基金代码"


def test_gbk_encoding_and_name_resolution(tmp_path):
    """GBK 编码 + 无代码列：按基金名称解析（名称登记在 fund_config）。"""
    db = _db(tmp_path)
    db.save_fund("000300", "沪深300指数", "000300")
    r = parse_statement(db, CSV_GBK, "b.csv")
    assert r["total"] == 2
    assert r["columns"]["code"] is None and r["columns"]["name"] == "基金名称"
    assert r["trades"][0]["fund_code"] == "000300"     # 名称 → 代码
    assert r["trades"][0]["action"] == "BUY" and r["trades"][0]["amount"] == 8000.0


def test_missing_key_column(tmp_path):
    db = _db(tmp_path)
    bad = "基金代码,基金名称\n110022,测试基金\n".encode("utf-8")
    import pytest
    with pytest.raises(ValueError, match="缺少关键列"):
        parse_statement(db, bad, "c.csv")


def test_endpoint_flow(tmp_path, monkeypatch):
    """端到端：CSV 上传 → 交易进决策日志、分红进分红表、去重计数。"""
    db = _db(tmp_path)
    db.save_fund("110022", "测试基金", "000300")

    import backend.api.app as app_mod
    monkeypatch.setattr(app_mod, "db", db)

    class FakeUpload:
        async def read(self):
            return CSV_UTF8.encode("utf-8")

        filename = "对账单.csv"
        content_type = "text/csv"

    result = asyncio.run(app_mod.import_statement(file=FakeUpload()))
    assert result["type"] == "file" and result["dividends"] == 1
    assert len(result["imported"]) == 3 and result["imported"][0]["nav"] is None
    assert db.query("SELECT COUNT(*) n FROM executions")[0]["n"] == 3
    assert db.query("SELECT COUNT(*) n FROM fund_dividends")[0]["n"] == 1

    # 重复上传：全部去重，无新增
    result2 = asyncio.run(app_mod.import_statement(file=FakeUpload()))
    assert result2["duplicates"] == 3 and len(result2["imported"]) == 0
    assert db.query("SELECT COUNT(*) n FROM executions")[0]["n"] == 3


def test_unsupported_extension(tmp_path, monkeypatch):
    import backend.api.app as app_mod
    monkeypatch.setattr(app_mod, "db", Database(tmp_path / "x.db"))

    class FakeUpload:
        async def read(self):
            return b"x"

        filename = "a.pdf"
        content_type = "application/pdf"

    import fastapi
    with pytest.raises(fastapi.HTTPException) as ei:
        asyncio.run(app_mod.import_statement(file=FakeUpload()))
    assert "仅支持" in ei.value.detail


import pytest  # noqa: E402
