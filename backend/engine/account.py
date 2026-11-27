"""账户核算（ROADMAP A 组，xalpha 对标）：交易流水 → 精确持仓成本与收益率归因。

以执行记录（executions）为交易流水、分红事件（fund_dividends）为补充，
按时间顺序推演每只基金的持仓：

- 份额与摊薄成本：申购外扣入账（现金成本含申购费），赎回按当时平均成本
  结转并确认已实现盈亏；现金分红回冲成本（可成负数 = 已回本）；红利再投
  只加份额不加成本。
- 摊薄成本单价 = 剩余成本 / 现持份额，可为负（历史盈利已覆盖本金）。
- 收益拆分：已实现（赎回）+ 浮动（现持仓市值 − 摊薄成本）+ 现金分红。
- 金额加权收益率 XIRR：现金流 = 申购流出（含费）/ 赎回流入（扣费）/
  现金分红流入，期末补上持仓市值，二分求内部收益率（年化）。
- 归因：XIRR 年化 vs 「买入首日持有至今」的基金净值年化——差值即申赎
  行为（择时 + 费率）的贡献，负值说明人工操作跑输拿住不动。
- 与手工录入的 fund_position.shares 对账：偏差超 1% 提示核对（导入的
  份额是权威，流水缺记/费率口径会累积误差）。

无流水的基金不进核算（持仓对账卡仍覆盖它们）；SKIP 与跳过信号天然
不在流水内。
"""
from __future__ import annotations

from datetime import date

from ..db import Database
from .executions import list_executions


class DividendError(ValueError):
    """分红事件不合法，API 层转 400。"""


def record_dividend(db: Database, fund_code: str, event_date: str, type_: str,
                    cash_amount: float = 0.0, shares: float = 0.0,
                    nav: float | None = None, note: str = "") -> int:
    """登记分红事件；同 (基金, 日期, 类型) 重复登记为改写。返回事件 id。"""
    from datetime import date as _date

    if type_ not in ("cash", "reinvest"):
        raise DividendError("type 必须是 cash（现金分红）或 reinvest（红利再投）")
    try:
        _date.fromisoformat(event_date)
    except ValueError as e:
        raise DividendError(f"event_date 不是合法日期（YYYY-MM-DD）：{event_date!r}") from e
    if type_ == "cash" and cash_amount <= 0:
        raise DividendError("现金分红金额必须大于 0")
    if type_ == "reinvest":
        if shares <= 0:
            raise DividendError("红利再投必须提供新增份额")
        if nav is not None and nav <= 0:
            raise DividendError("分红净值必须大于 0")
    cur = db.execute(
        """INSERT OR REPLACE INTO fund_dividends
           (fund_code, event_date, type, cash_amount, shares, nav, note)
           VALUES (?,?,?,?,?,?,?)""",
        (fund_code, event_date, type_, cash_amount, shares, nav, note))
    return int(cur.lastrowid or 0)


def delete_dividend(db: Database, event_id: int) -> bool:
    cur = db.execute("DELETE FROM fund_dividends WHERE id=?", (event_id,))
    return cur.rowcount > 0


def _xirr(flows: list[tuple[str, float]], terminal_value: float,
          terminal_date: str) -> float | None:
    """金额加权收益率（年化）。flows 为 (日期, 现金流)，流出为负。

    解 Σ cf_i/(1+r)^(t_i/365) + terminal/(1+r)^(T/365) = 0，r ∈ (-0.95, 20)
    二分 60 次收敛到 1e-7；无解（现金流与期末市值同号等）返回 None。
    """
    pts = [(d, c) for d, c in flows if c != 0]
    if not pts:
        return None
    d0 = date.fromisoformat(min(pts[0][0], terminal_date))
    exps = [(date.fromisoformat(d) - d0).days / 365.0 for d, _ in pts]
    t_exp = (date.fromisoformat(terminal_date) - d0).days / 365.0

    def npv(r: float) -> float:
        return sum(c / (1 + r) ** t for t, (_, c) in zip(exps, pts)) \
            + terminal_value / (1 + r) ** t_exp

    lo, hi = -0.95, 1e4  # 短持有期高收益年化可达数千
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-7:
            return round(mid, 5)
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return round((lo + hi) / 2, 5)


def _annualize(total_pct: float, days: int) -> float | None:
    """区间累计收益 % → 年化 %（不足 30 天不给，噪声太大）。"""
    if days < 30:
        return None
    return round(((1 + total_pct / 100) ** (365.0 / days) - 1) * 100, 2)


def account_report(db: Database, fund_names: dict[str, str] | None = None,
                   flow_limit: int = 30) -> dict:
    """全账户核算：逐基金流水推演 + 汇总。"""
    names = fund_names or {}
    exec_rows = list_executions(db, limit=500)
    nav_rows = db.query(
        "SELECT fund_code, trade_date, nav FROM fund_nav WHERE nav IS NOT NULL ORDER BY trade_date")
    latest_nav: dict[str, tuple[str, float]] = {}
    for r in nav_rows:
        latest_nav[r["fund_code"]] = (r["trade_date"], float(r["nav"]))
    div_rows = db.query(
        """SELECT id, fund_code, event_date, type, cash_amount, shares, nav, note
           FROM fund_dividends ORDER BY event_date""")

    funds_out: list[dict] = []
    totals = {"market_value": 0.0, "cost_total": 0.0, "realized_pnl": 0.0,
              "unrealized_pnl": 0.0, "dividends_cash": 0.0, "fees_paid": 0.0,
              "total_pnl": 0.0}
    portfolio_flow: list[tuple[str, float]] = []
    portfolio_terminal = 0.0
    portfolio_first = portfolio_last = None

    codes = sorted({r["fund_code"] for r in exec_rows}
                   | {d["fund_code"] for d in div_rows})
    for code in codes:
        events: list[tuple[str, str, dict]] = []  # (日期, 类型, 数据)
        for r in exec_rows:
            if r["fund_code"] != code or r["action"] not in ("BUY", "SELL"):
                continue
            events.append((r["exec_date"], "trade", dict(r)))
        for d in div_rows:
            if d["fund_code"] == code:
                events.append((d["event_date"], "div", dict(d)))
        events.sort(key=lambda e: (e[0], 0 if e[1] == "trade" else 1))

        flows: list[tuple[str, float]] = []
        shares = cost_total = realized = fees_paid = dividends_cash = 0.0
        first_date = last_date = None
        flow_records: list[dict] = []
        for d, kind, e in events:
            if kind == "trade":
                amount = float(e["amount"] or 0.0)
                fee = float(e.get("fee") or 0.0)
                fees_paid += fee
                first_date = first_date or d
                last_date = d
                if e["action"] == "BUY":
                    trade_shares = (amount - fee) / e["nav"] if (e["nav"] and amount) else 0.0
                    shares += trade_shares
                    cost_total += amount
                    flows.append((d, -(amount)))
                    flow_records.append({"date": d, "type": "申购", "amount": -amount,
                                         "shares": round(trade_shares, 2), "nav": e["nav"],
                                         "fee": fee, "note": e.get("note", "")})
                else:
                    trade_shares = amount / e["nav"] if (e["nav"] and amount) else 0.0
                    proceeds = amount - fee
                    avg = cost_total / shares if shares > 1e-9 else 0.0
                    realized += proceeds - avg * trade_shares
                    shares = max(0.0, shares - trade_shares)
                    cost_total = max(0.0, cost_total - avg * trade_shares)
                    flows.append((d, proceeds))
                    flow_records.append({"date": d, "type": "赎回", "amount": proceeds,
                                         "shares": round(trade_shares, 2), "nav": e["nav"],
                                         "fee": fee, "note": e.get("note", "")})
            else:
                first_date = first_date or d
                last_date = d
                if e["type"] == "cash":
                    dividends_cash += float(e["cash_amount"] or 0.0)
                    cost_total = max(0.0, cost_total - float(e["cash_amount"] or 0.0))
                    flows.append((d, float(e["cash_amount"] or 0.0)))
                    flow_records.append({"date": d, "type": "现金分红",
                                         "amount": float(e["cash_amount"] or 0.0),
                                         "shares": 0.0, "nav": e["nav"], "fee": 0.0,
                                         "note": e.get("note", "")})
                else:
                    shares += float(e["shares"] or 0.0)  # 再投：只加份额不加成本
                    flow_records.append({"date": d, "type": "红利再投",
                                         "amount": 0.0,
                                         "shares": round(float(e["shares"] or 0.0), 2),
                                         "nav": e["nav"], "fee": 0.0, "note": e.get("note", "")})

        nav_date, nav = latest_nav.get(code, (None, None))
        market_value = shares * nav if nav else 0.0
        unrealized = market_value - cost_total
        total_pnl = realized + unrealized + dividends_cash

        xirr = _xirr(flows, market_value, nav_date or last_date or date.today().isoformat()) \
            if flows and nav_date else None
        # 归因基准：首笔事件日持有至今的基金净值涨幅（年化）——申赎行为对照线
        nav0 = _nav_at_first(code, first_date, nav_rows)
        fund_growth = (nav / nav0 - 1) * 100 if (nav and nav0) else None
        hold_ann = _annualize(
            fund_growth,
            (date.fromisoformat(nav_date) - date.fromisoformat(first_date)).days) \
            if (fund_growth is not None and first_date and nav_date
                and date.fromisoformat(nav_date) > date.fromisoformat(first_date)) else None

        # 对账：流水推演份额 vs 手工录入份额
        pos = db.query("SELECT shares FROM fund_position WHERE fund_code=?", (code,))
        manual_shares = float(pos[0]["shares"]) if pos and pos[0]["shares"] else None
        drift = (abs(shares - manual_shares) / manual_shares
                 if manual_shares and manual_shares > 1e-9 else None)

        funds_out.append({
            "fund_code": code, "fund_name": names.get(code, code),
            "trade_count": sum(1 for _, k, _ in events if k == "trade"),
            "shares": round(shares, 2), "avg_cost": round(cost_total / shares, 4) if shares > 1e-9 else None,
            "latest_nav": nav, "latest_nav_date": nav_date, "market_value": round(market_value, 2),
            "cost_total": round(cost_total, 2), "realized_pnl": round(realized, 2),
            "unrealized_pnl": round(unrealized, 2), "dividends_cash": round(dividends_cash, 2),
            "fees_paid": round(fees_paid, 2), "total_pnl": round(total_pnl, 2),
            "xirr": xirr, "fund_growth_pct": round(fund_growth, 2) if fund_growth is not None else None,
            "hold_annualized_pct": hold_ann,
            "manual_shares": manual_shares,
            "shares_drift": round(drift, 4) if drift is not None else None,
            "flows": list(reversed(flow_records))[:flow_limit],
            "flow_count": len(flow_records),
        })

        totals["market_value"] += market_value
        totals["cost_total"] += cost_total
        totals["realized_pnl"] += realized
        totals["unrealized_pnl"] += unrealized
        totals["dividends_cash"] += dividends_cash
        totals["fees_paid"] += fees_paid
        totals["total_pnl"] += total_pnl
        if flows:
            portfolio_flow.extend(flows)
            portfolio_terminal += market_value
            fd = min(f[0] for f in flows)
            ld = max(f[0] for f in flows)
            portfolio_first = min(portfolio_first or fd, fd)
            portfolio_last = max(portfolio_last or ld, ld)

    portfolio_xirr = _xirr(portfolio_flow, portfolio_terminal,
                           latest_nav_date[0] if (latest_nav_date := _latest_any(latest_nav)) else date.today().isoformat()) \
        if portfolio_flow and portfolio_terminal else None
    totals = {k: round(v, 2) for k, v in totals.items()}

    return {
        "funds": funds_out,
        "totals": {**totals, "xirr": portfolio_xirr},
        "has_flow": bool(funds_out),
    }


def _nav_at_first(fund_code: str, first_date: str | None, nav_rows) -> float | None:
    """该基金首笔交易日（或其后首个有净值日）的净值——持有不动基准的起点。"""
    if not first_date:
        return None
    for r in nav_rows:
        if (r["fund_code"] == fund_code and r["trade_date"] >= first_date
                and r["nav"] is not None):
            return float(r["nav"])
    return None


def _latest_any(latest_nav: dict[str, tuple[str, float]]) -> tuple[str, float] | None:
    candidates = [v for v in latest_nav.values()]
    return max(candidates, key=lambda x: x[0]) if candidates else None
