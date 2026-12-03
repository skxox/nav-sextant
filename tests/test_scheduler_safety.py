"""调度安全网测试：漏跑补跑 / 心跳已存在不重跑 / 窗口外不跑（F 组加固）。"""
from __future__ import annotations

from datetime import date, datetime, time
from pathlib import Path

import pytest

from backend.config import AppConfig, FundSpec, LLMSettings, SchedulerSettings, Settings
from backend.db import Database
from backend.engine.scheduler import DailyScheduler

FUND = FundSpec(code="110022", name="测试", benchmark_index="000300")


def _cfg(tmp_path: Path, enabled=True, intraday=True, run_at="18:00", intraday_at="14:35"):
    return AppConfig(
        funds=[FUND], settings=Settings(),
        llm=LLMSettings(model="m", api_key="k"),
        scheduler=SchedulerSettings(enabled=enabled, run_at=run_at, weekdays_only=False,
                                    intraday_enabled=intraday, intraday_run_at=intraday_at),
        db_path=tmp_path / "cfg.db",
    )


def _sch(tmp_path, cfg):
    db = Database(tmp_path / "s.db")
    sch = DailyScheduler(cfg, db)
    fired = []
    # 真实 job 会经 pipeline 写心跳；桩同步写，供安全网去重判断
    sch._run_job = lambda: (fired.append("daily"), db.log_run("ok", trade_date="2026-12-03"))
    sch._run_intraday_job = lambda: (fired.append("intraday"),
                                     db.log_run("intraday_ok", trade_date="2026-12-03"))
    return sch, db, fired


def _dt(h, m):
    return datetime(2026, 12, 3, h, m)


def test_safety_net_fires_missed_intraday(tmp_path, monkeypatch):
    import backend.collectors.trading_calendar as cal
    monkeypatch.setattr(cal, "is_trading_day", lambda d: True)
    cfg = _cfg(tmp_path)
    sch, db, fired = _sch(tmp_path, cfg)
    sch._safety_net(now=_dt(14, 40))
    assert fired == ["intraday"]               # 盘中漏跑补跑
    assert db.last_run()["status"] == "intraday_ok"


def test_safety_net_no_refire_when_heartbeat_exists(tmp_path, monkeypatch):
    import backend.collectors.trading_calendar as cal
    monkeypatch.setattr(cal, "is_trading_day", lambda d: True)
    cfg = _cfg(tmp_path)
    sch, db, fired = _sch(tmp_path, cfg)
    db.log_run("intraday_ok", trade_date="2026-12-03")
    sch._safety_net(now=_dt(14, 40))
    assert fired == []                          # 心跳已存在：不重跑


def test_safety_net_window_ends_at_1459(tmp_path, monkeypatch):
    """15:00 已截单：14:59 补跑、15:00 后不再补。"""
    import backend.collectors.trading_calendar as cal
    monkeypatch.setattr(cal, "is_trading_day", lambda d: True)
    cfg = _cfg(tmp_path)
    sch, db, fired = _sch(tmp_path, cfg)
    sch._safety_net(now=_dt(14, 59))
    assert fired == ["intraday"]
    sch._safety_net(now=_dt(15, 0))
    assert fired == ["intraday"]


def test_safety_net_daily_missed(tmp_path, monkeypatch):
    import backend.collectors.trading_calendar as cal
    monkeypatch.setattr(cal, "is_trading_day", lambda d: True)
    cfg = _cfg(tmp_path, intraday=False)
    sch, db, fired = _sch(tmp_path, cfg)
    sch._safety_net(now=_dt(20, 0))             # 18:00 已过、无心跳 → 补跑晚间
    assert fired == ["daily"]
    sch._safety_net(now=_dt(20, 5))
    assert fired == ["daily"]                   # 心跳已有（晚间 ok）不重跑


def test_safety_net_respects_disabled_and_non_trading(tmp_path, monkeypatch):
    import backend.collectors.trading_calendar as cal
    monkeypatch.setattr(cal, "is_trading_day", lambda d: False)
    cfg = _cfg(tmp_path)
    sch, db, fired = _sch(tmp_path, cfg)
    sch._safety_net(now=_dt(14, 40))
    assert fired == []                          # 非交易日不补
    monkeypatch.setattr(cal, "is_trading_day", lambda d: True)
    cfg_off = _cfg(tmp_path, intraday=False)
    sch2, db2, fired2 = _sch(tmp_path / "off", cfg_off)
    sch2._safety_net(now=_dt(14, 40))
    assert fired2 == []                         # 盘中未启用不补
