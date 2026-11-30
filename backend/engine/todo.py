"""今日待办（ROADMAP E 组）：开盘前一页汇总「今天要做什么」。

汇总口径：
- 「今天要做的」= 最新一批信号中可执行（BUY/SELL 且风控通过）且尚未
  记录执行/跳过的操作，附操作参数（目标仓位/当前仓位/变动/金额估算，
  与 actionable 推送同源）；超过 1 个交易日的标「迟到」——复盘口径按
  T+1 入场，迟到的信号入场假设已失真，提示优先跳过。
- 已处理的计入完成统计；被风控拦截的明确列出「不执行」。
- 待净值确认的执行记录（T+1 晚间净值发布后自动转确认）单独列出。
- 信号新鲜度：最新信号距今的交易日差超过 1 → 调度或数据中断告警
  （数据守门的页面侧呼应）。
"""
from __future__ import annotations

from ..db import Database
from .guards import _trading_day_gap
from ..notify import build_action_items
from .executions import list_executions
from .pipeline import action_context, rebuild_signal_views

STALE_SIGNAL_LAG = 1  # 最新信号落后今天的交易日数超过此值 → 新鲜度告警


def build_todo(db: Database, fund_names: dict[str, str],
               trading_days: set[str] | None = None, today: str | None = None) -> dict:
    """构建今日待办结构。trading_days/today 可注入（测试），缺省走交易日历与当天。"""
    from datetime import date as _date
    today = today or _date.today().isoformat()

    rows = db.get_latest_signals()
    signals = rebuild_signal_views(db, rows, fund_names)
    items = build_action_items(signals, action_context(db))

    exec_map = {f"{r['fund_code']}|{r['signal_date']}": r
                for r in list_executions(db, limit=500) if r["signal_date"]}

    open_items, done_items, blocked = [], [], []
    for it in items:
        rec = exec_map.get(f"{it.fund_code}|{it.signal_date}")
        if not it.risk_passed:
            blocked.append({"fund_code": it.fund_code, "fund_name": it.fund_name,
                            "action": it.action, "risk_summary": it.risk_summary})
            continue
        if not it.actionable:
            continue  # HOLD 且风控通过：观望态，不进待办也不进拦截
        row = {"item": it.to_dict(),
               "exec_status": rec["action"] if rec else None,  # BUY/SELL/SKIP
               "age_days": _trading_day_gap(trading_days, it.signal_date, today)}
        (open_items if rec is None else done_items).append(row)

    pending = [r for r in list_executions(db, limit=100) if r["status"] == "pending"]
    latest = max((s.trade_date for s in signals), default=None)
    stale_lag = _trading_day_gap(trading_days, latest, today) if latest else None

    n_exec = sum(1 for r in done_items if r["exec_status"] != "SKIP")
    n_skip = len(done_items) - n_exec
    parts = [f"今日 {len(open_items)} 项待操作" if open_items else "今日无待办操作"]
    if n_exec or n_skip:
        parts.append(f"已处理 {n_exec + n_skip}（执行 {n_exec} · 跳过 {n_skip}）")
    if pending:
        parts.append(f"{len(pending)} 条执行记录待净值确认")
    summary = "；".join(parts)

    return {
        "as_of": today,
        "signal_date": latest,
        "stale_lag_days": stale_lag,
        "signal_stale": bool(stale_lag is not None and stale_lag > STALE_SIGNAL_LAG),
        "open": open_items,
        "done": done_items,
        "blocked": blocked,
        "pending_confirmations": [
            {"fund_name": p["fund_name"], "exec_date": p["exec_date"],
             "action": p["action"], "amount": p["amount"]} for p in pending],
        "summary": summary,
    }
