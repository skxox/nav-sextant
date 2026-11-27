"""执行滑点跟踪（ROADMAP E 组）：人工成交价 vs 信号时点价。

场外基金的人工执行链路：T 日收盘后出信号 → 人次日（T+1）15:00 前下单
→ 按 T+1 官方净值成交。成交净值相对信号时点价（T 日净值）的漂移即
人工执行的滑点——买贵了/卖便宜了是执行链路的真实成本，与信号质量
（复盘模块度量的是「方向对不对」）相互独立：

    滑点% = (成交净值 / 信号日净值 − 1) × 100 × 方向（BUY +1 / SELL −1）

> 0 = 劣化（买贵 / 卖便宜），< 0 = 反而拿到更好价格（如 BUY 恰逢回调）。
统计平均/中位/不利占比/执行迟到天数（按基金净值序列的交易日计），
按基金分组；SKIP 与人工操作（无关联信号）不参与；净值未确认的执行
记录单列 pending，确认后自动纳入。

结论解读：样本 <5 不下结论；均值 ≤0 无系统性劣化；0–0.5% 成本可控；
≥0.5% 偏高（考虑信号次日尽早下单，迟到执行显著放大滑点）。
"""
from __future__ import annotations

import numpy as np

from ..db import Database
from .executions import list_executions

MIN_SAMPLES = 5


def _verdict(n: int, avg: float | None, adverse_rate: float | None) -> str:
    if n == 0:
        return "暂无可统计的信号执行（在信号页记录执行、净值确认后此处出统计）"
    if n < MIN_SAMPLES:
        return f"样本不足（{n} < {MIN_SAMPLES} 条已确认执行，积累后重试）"
    assert avg is not None and adverse_rate is not None
    if avg <= 0:
        return f"平均滑点 {avg:+.2f}%：人工执行无系统性劣化（不利占比 {adverse_rate:.0%}）"
    if avg < 0.5:
        return f"平均滑点 {avg:+.2f}%：执行成本可控（不利占比 {adverse_rate:.0%}）"
    return (f"平均滑点 {avg:+.2f}%：执行劣化偏高（不利占比 {adverse_rate:.0%}）"
            "——考虑信号次日尽早下单，迟到执行会放大滑点")


def _nav_index(db: Database, fund_code: str | None) -> dict[str, tuple[list[str], dict[str, int], dict[str, float]]]:
    """各基金净值序列 → (日期升序表, 日期→序号, 日期→净值)。"""
    where, params = "", ()
    if fund_code:
        where, params = " AND fund_code=?", (fund_code,)
    out: dict[str, tuple[list[str], dict[str, int], dict[str, float]]] = {}
    for r in db.query(
            f"SELECT fund_code, trade_date, nav FROM fund_nav WHERE nav IS NOT NULL{where} "
            "ORDER BY fund_code, trade_date", params):
        dates, idx, navs = out.setdefault(r["fund_code"], ([], {}, {}))
        dates.append(r["trade_date"])
        idx[r["trade_date"]] = len(dates) - 1
        navs[r["trade_date"]] = float(r["nav"])
    return out


def slippage_report(db: Database, fund_code: str | None = None,
                    fund_names: dict[str, str] | None = None) -> dict:
    """执行滑点统计：逐条明细 + 汇总 + 分基金 + 结论。"""
    names = fund_names or {}
    nav_idx = _nav_index(db, fund_code)
    rows = list_executions(db, fund_code, limit=500, fund_names=names)

    records: list[dict] = []
    excluded = {"pending": 0, "manual": 0, "skip": 0, "no_ref": 0}
    for r in rows:
        if r["action"] == "SKIP":
            excluded["skip"] += 1
            continue
        if not r["signal_date"]:
            excluded["manual"] += 1
            continue
        if r["nav"] is None:  # 成交净值尚未发布
            excluded["pending"] += 1
            continue
        series = nav_idx.get(r["fund_code"])
        ref = series[2].get(r["signal_date"]) if series else None
        if ref is None or ref <= 0:
            excluded["no_ref"] += 1
            continue
        dates, idx, _ = series
        sign = 1.0 if r["action"] == "BUY" else -1.0
        records.append({
            "id": r["id"], "fund_code": r["fund_code"],
            "fund_name": r.get("fund_name", r["fund_code"]),
            "signal_date": r["signal_date"], "exec_date": r["exec_date"],
            "action": r["action"], "amount": r["amount"],
            "ref_nav": round(ref, 4), "fill_nav": round(float(r["nav"]), 4),
            "slippage_pct": round((float(r["nav"]) / ref - 1) * 100 * sign, 3),
            "lag_days": idx.get(r["exec_date"], idx[r["signal_date"]]) - idx[r["signal_date"]],
        })

    def _agg(rs: list[dict]) -> dict:
        n = len(rs)
        if not n:
            return {"n": 0, "avg_slippage_pct": None, "median_slippage_pct": None,
                    "adverse_rate": None, "avg_lag_days": None}
        slips = np.array([r["slippage_pct"] for r in rs])
        lags = np.array([r["lag_days"] for r in rs])
        return {
            "n": n,
            "avg_slippage_pct": round(float(slips.mean()), 3),
            "median_slippage_pct": round(float(np.median(slips)), 3),
            "adverse_rate": round(float((slips > 1e-9).mean()), 3),
            "avg_lag_days": round(float(lags.mean()), 2),
        }

    stats = _agg(records)
    by_fund: dict[str, list[dict]] = {}
    for r in records:
        by_fund.setdefault(r["fund_code"], []).append(r)
    funds = [{"fund_code": c, "fund_name": rs[0]["fund_name"], **_agg(rs)}
             for c, rs in sorted(by_fund.items())]

    return {
        "stats": stats,
        "by_fund": funds,
        "records": records,
        "excluded": excluded,
        "verdict": _verdict(stats["n"], stats["avg_slippage_pct"], stats["adverse_rate"]),
    }
