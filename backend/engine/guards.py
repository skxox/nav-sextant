"""末端信号守卫集：极端行情 / 数据质量 / 最小交易幅度 / 抖动抑制。

执行顺序（pipeline 风控通过后）：extreme_mode_guard → data_guard →
min_trade_guard → whipsaw_guard——极端行情保守模式优先级最高（危机里
不接飞刀），原料把关次之，费率磨损优化垫底。

- whipsaw_guard：冷却期内反向信号压制（ROADMAP A 组）
- min_trade_guard：调仓幅度低于阈值压制（ROADMAP A 组）
- data_guard：净值缺失/滞后超限压制为「数据不足 HOLD」、持仓过期提示
  （ROADMAP D 组）——决策的原料把关，宁可不出信号不出错信号
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from ..db import Database

NAV_MIN_POINTS = 30        # 净值最少样本数（风险面 Agent 的评估下限）
HOLDINGS_MAX_AGE_DAYS = 130  # 持仓报告过期阈值（季报 + 缓冲）


def _baseline(db: Database, fund_code: str, trade_date: str) -> tuple[float | None, str]:
    """压制为 HOLD 时的维持仓位基准：实际持仓 → 上次信号仓位 → 无。"""
    pos_row = db.query(
        "SELECT position FROM fund_position WHERE fund_code=?", (fund_code,))
    if pos_row and pos_row[0]["position"] is not None:
        return float(pos_row[0]["position"]), "实际持仓"
    last = db.query(
        """SELECT target_position FROM signals
           WHERE fund_code=? AND trade_date < ? ORDER BY trade_date DESC LIMIT 1""",
        (fund_code, trade_date))
    if last and last[0]["target_position"] is not None:
        return float(last[0]["target_position"]), "上次信号仓位"
    return None, ""


def _trading_day_gap(trading_days: set[str] | None, latest: str, trade_date: str) -> int:
    """(latest, trade_date] 内的交易日数——按交易日而非自然日计，
    长假期（春节 8 天）不会把正常数据误判为中断。"""
    if latest == trade_date:
        return 0
    if trading_days is None:
        from ..collectors.trading_calendar import trade_dates
        trading_days = trade_dates()
    return sum(1 for i in range((date.fromisoformat(trade_date)
                                 - date.fromisoformat(latest)).days)
               if (d := date.fromordinal(date.fromisoformat(latest).toordinal() + i + 1)
                   ).isoformat() in trading_days)


def extreme_mode_guard(db: Database, trade_date: str, fund_code: str,
                       action: str, target_position: float, reasons: list[str],
                       benchmark_index: str, drop_5d: float, vol_20d: float,
                       trading_days: set[str] | None = None
                       ) -> tuple[str, float, list[str]]:
    """极端行情保守模式（ROADMAP C 组）：急跌/高波动触发当日禁止加仓。

    触发条件（基于基准指数，≤trade_date 数据，确定性可复现）：
    - 急跌：指数 5 日收盘跌幅 ≤ drop_5d（默认 -8%，0 关闭该触发器）
    - 高波动：指数 20 日年化波动 ≥ vol_20d（默认 35%，0 关闭该触发器）
    行为：BUY 压制为 HOLD 并维持基准仓位（危机不接飞刀）；SELL/HOLD
    照常通过——风险解除通道必须保持畅通。
    """
    reasons = list(reasons)
    if action not in ("BUY",):
        return action, target_position, reasons

    closes = [float(r["close"]) for r in db.query(
        "SELECT close FROM index_daily WHERE index_code=? AND close IS NOT NULL "
        "AND trade_date <= ? ORDER BY trade_date", (benchmark_index, trade_date))]
    triggers: list[str] = []
    if drop_5d < 0 and len(closes) >= 6 and closes[-1] > 0:
        drop = closes[-1] / closes[-6] - 1
        if drop <= drop_5d:
            triggers.append(f"指数 5 日 {drop:.1%} ≤ {drop_5d:.0%}")
    if vol_20d > 0 and len(closes) >= 21:
        rets = pd.Series(closes[-21:]).pct_change().dropna()
        vol = float(rets.std() * np.sqrt(252))
        if vol >= vol_20d:
            triggers.append(f"指数 20 日年化波动 {vol:.0%} ≥ {vol_20d:.0%}")
    if not triggers:
        return action, target_position, reasons

    basis, _ = _baseline(db, fund_code, trade_date)
    reason = (f"[extreme] 极端行情保守模式：{'；'.join(triggers)}"
              f"——危机当日禁止加仓，维持仓位 {basis:.0%}" if basis is not None
              else f"[extreme] 极端行情保守模式：{'；'.join(triggers)}——危机当日禁止加仓")
    return "HOLD", (basis if basis is not None else 0.0), reasons + [reason]


def data_guard(db: Database, trade_date: str, fund_code: str,
               action: str, target_position: float, reasons: list[str],
               nav_lag_days: int, trading_days: set[str] | None = None
               ) -> tuple[str, float, list[str]]:
    """数据质量守门（ROADMAP D 组）：原料不新鲜 → 「数据不足 HOLD」。

    - 净值样本 < NAV_MIN_POINTS 或滞后超 nav_lag_days 个交易日 → 压制
      HOLD 并维持基准仓位（数据源中断时宁可不出信号）
    - 持仓报告过期 / 缺失 → 仅追加 [data_guard] 提示不压制（持仓只影响
      T-1 估算精度，动量/估值因子不依赖）
    - nav_lag_days = 0 关闭压制（持仓提示不受开关影响）
    """
    reasons = list(reasons)

    h = db.query(
        "SELECT MAX(report_date) AS mx FROM fund_holdings WHERE fund_code=?", (fund_code,))
    if h and h[0]["mx"]:
        age = (date.fromisoformat(trade_date) - date.fromisoformat(h[0]["mx"])).days
        if age > HOLDINGS_MAX_AGE_DAYS:
            reasons.append(f"[data_guard] 持仓数据已过期 {age} 天（最新报告 "
                           f"{h[0]['mx']}），T-1 估算精度受限")
    else:
        reasons.append("[data_guard] 无持仓数据，T-1 估算不可用（不影响动量/估值因子）")

    if nav_lag_days <= 0 or action not in ("BUY", "SELL"):
        return action, target_position, reasons

    row = db.query(
        """SELECT MAX(trade_date) AS mx, COUNT(*) AS n FROM fund_nav
           WHERE fund_code=? AND nav IS NOT NULL""", (fund_code,))[0]
    basis, _ = _baseline(db, fund_code, trade_date)
    hold_target = basis if basis is not None else 0.0

    n = row["n"] or 0
    if n < NAV_MIN_POINTS:
        reasons.append(f"[data_guard] 净值样本不足（{n} < {NAV_MIN_POINTS}），"
                       "无法可靠评估趋势与风险 → 数据不足 HOLD")
        return "HOLD", hold_target, reasons
    if row["mx"] is None:
        reasons.append("[data_guard] 无净值数据 → 数据不足 HOLD")
        return "HOLD", hold_target, reasons
    lag = _trading_day_gap(trading_days, row["mx"], trade_date)
    if lag > nav_lag_days:
        reasons.append(f"[data_guard] 净值滞后 {lag} 个交易日（最新 {row['mx']}，"
                       f"容忍 {nav_lag_days}），数据源疑似中断 → 数据不足 HOLD")
        return "HOLD", hold_target, reasons
    return action, target_position, reasons


# ---------- 抖动抑制（whipsaw guard）----------
# 冷却期模式：反向信号在上次反向信号的 N 个交易日内压制为 HOLD 并维持
# 原仓位——阈值附近来回穿越是合成信号的固有噪声，冷却期以牺牲反应速度
# 换申赎磨损下降。考察印证：llm-quant 实盘正被 whipsaw 拖累（回测 Sharpe
# 2.2 vs 实盘落后基准 6%）；场外基金 T+1 申赎费率高的场景下磨损更重。
# 间隔 = (上次信号日, 今日] 内的净值天数；今日净值未入库（T+1 发布常态）
# 时补 1；上次信号日后无净值数据时退化为自然日数。


def whipsaw_guard(db: Database, trade_date: str, fund_code: str,
                  action: str, target_position: float, reasons: list[str],
                  cooldown_days: int) -> tuple[str, float, list[str]]:
    """末端信号整形：冷却期内反向 → HOLD + 维持原仓位。

    返回 (action, target_position, reasons)；reasons 追加 [whipsaw] 标记
    供信号历史与告警追溯。
    """
    if cooldown_days <= 0 or action not in ("BUY", "SELL"):
        return action, target_position, reasons

    last = db.query(
        """SELECT trade_date, action, target_position FROM signals
           WHERE fund_code=? AND action != 'HOLD' AND trade_date < ?
           ORDER BY trade_date DESC LIMIT 1""",
        (fund_code, trade_date))
    if not last:
        return action, target_position, reasons
    last = last[0]
    if last["action"] == action:  # 同向信号不构成翻烙饼
        return action, target_position, reasons

    # 交易日间隔 = (上次信号日, 今日] 内的净值天数；今日净值未入库时补 1
    row = db.query(
        """SELECT COUNT(*) AS n, MAX(trade_date) AS mx FROM fund_nav
           WHERE fund_code=? AND trade_date > ? AND trade_date <= ?""",
        (fund_code, last["trade_date"], trade_date))[0]
    if row["mx"] == trade_date:
        gap = row["n"]           # 今日净值已入库（如重跑历史日）
    elif row["mx"] is not None:
        gap = row["n"] + 1       # 今日净值未到（T+1 发布常态）：今日仍计 1 日
    else:  # 上次信号日后无任何净值数据：退化为自然日差
        gap = (date.fromisoformat(trade_date) - date.fromisoformat(last["trade_date"])).days

    if gap > cooldown_days:
        return action, target_position, reasons

    prev_pos = float(last["target_position"] or 0.0)
    reason = (f"[whipsaw] 反向信号冷却中：距上次 {last['action']}"
              f"（{last['trade_date']}，{gap} 交易日）≤ {cooldown_days} 日，"
              f"维持仓位 {prev_pos:.0%}")
    return "HOLD", prev_pos, list(reasons) + [reason]


# ---------- 最小交易幅度（min trade guard）----------
# 目标仓位变动低于阈值时不出调仓信号——场外基金申赎费率高（申购 ~0.15%、
# 赎回 0.5% 起、7 日内 1.5%），频繁小额调仓的费率成本直接吃掉调仓收益。
# 无开源项目覆盖：场外基金申赎费率为本场景特有（ROADMAP A 组）。
#
# 基准仓位：优先 fund_position 表（人记录的实际持仓）；缺失时回落上一条
# 信号的目标仓位；两者皆缺则不压制（无基准无从比较）。
# 注意：风控否决的信号（target 已被置 0）不走此守卫——风控优先于磨损优化。


def min_trade_guard(db: Database, trade_date: str, fund_code: str,
                    action: str, target_position: float, reasons: list[str],
                    min_change: float) -> tuple[str, float, list[str]]:
    """末端信号整形：调仓幅度低于阈值 → HOLD + 维持基准仓位。

    返回 (action, target_position, reasons)；reasons 追加 [min_trade] 标记。
    """
    if min_change <= 0 or action not in ("BUY", "SELL"):
        return action, target_position, reasons

    current, basis = _baseline(db, fund_code, trade_date)
    if current is None:
        return action, target_position, reasons  # 无基准：不压制

    delta = abs(target_position - current)
    if delta >= min_change - 1e-9:  # 容差：浮点表示下 0.30-0.25 略小于 0.05
        return action, target_position, reasons

    reason = (f"[min_trade] 调仓幅度 {delta:.1%} 低于最小交易幅度 "
              f"{min_change:.0%}（基准：{basis} {current:.0%} → 目标 "
              f"{target_position:.0%}），维持现仓位避免费率磨损")
    return "HOLD", current, list(reasons) + [reason]
