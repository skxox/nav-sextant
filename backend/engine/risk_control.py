"""硬风控前置检查：确定性规则，任何信号（含 LLM 主张）必须通过。

fail-closed 原则：检查所需数据缺失时按不通过处理，宁可不交易。
"""
from __future__ import annotations

from dataclasses import dataclass

from .orchestrator import CompositeSignal
from ..config import Settings


@dataclass
class RiskCheckResult:
    passed: bool
    checks: list[dict]

    @property
    def summary(self) -> str:
        failed = [c["name"] for c in self.checks if not c["passed"]]
        return "通过" if not failed else f"拦截：{'、'.join(failed)}"


def check(signal: CompositeSignal, settings: Settings,
          current_position: float | None, portfolio_drawdown: float | None,
          portfolio_totals: dict | None = None) -> RiskCheckResult:
    """portfolio_totals（可选，pipeline 查库填充）：{total_position: 组合合计仓位,
    sector: 本基金板块标签, sector_total: 同板块基金合计现仓（不含建议）}。
    缺省 None 时现金缓冲退回用单基金仓位（兼容旧调用）。"""
    checks: list[dict] = []

    # 1. 单基金仓位上限
    if signal.action == "BUY":
        ok = signal.target_position <= settings.max_single_fund_position + 1e-9
        checks.append({
            "name": "单基仓位上限",
            "passed": bool(ok),
            "detail": f"建议仓位 {signal.target_position:.0%} ≤ 上限 {settings.max_single_fund_position:.0%}",
        })

    # 2. 组合回撤限制：回撤超限时禁止加仓
    if signal.action == "BUY" and portfolio_drawdown is not None:
        ok = abs(portfolio_drawdown) < settings.max_drawdown
        checks.append({
            "name": "组合最大回撤",
            "passed": bool(ok),
            "detail": f"当前回撤 {portfolio_drawdown:.1%}，阈值 {settings.max_drawdown:.0%}，"
                      f"{'允许' if ok else '回撤超限禁止加仓'}",
        })

    # 3. 现金缓冲：组合合计仓位为口径（缺组合口径时退回单基金仓位），数据缺失 fail-closed
    if signal.action == "BUY":
        total_now = (portfolio_totals.get("total_position")
                     if portfolio_totals and portfolio_totals.get("total_position") is not None
                     else current_position)
        if total_now is None:
            checks.append({"name": "现金缓冲", "passed": False, "detail": "当前仓位数据缺失，fail-closed 拦截"})
        else:
            ok = total_now + signal.target_position <= 1.0 - settings.cash_buffer + 1e-9
            checks.append({
                "name": "现金缓冲",
                "passed": bool(ok),
                "detail": f"组合总仓位 {total_now:.0%} + 建议 {signal.target_position:.0%} "
                          f"vs 现金缓冲下限 {settings.cash_buffer:.0%}",
            })

    # 4. 行业集中度：同板块（sector 标签）基金合计仓位上限，只约束 BUY
    if (signal.action == "BUY" and settings.max_sector_concentration > 0
            and portfolio_totals and portfolio_totals.get("sector")
            and portfolio_totals.get("sector_total") is not None):
        cap = settings.max_sector_concentration
        sector_total = portfolio_totals["sector_total"]
        projected = sector_total + signal.target_position
        ok = projected <= cap + 1e-9
        checks.append({
            "name": "行业集中度",
            "passed": bool(ok),
            "detail": (f"板块「{portfolio_totals['sector']}」现仓合计 {sector_total:.0%} "
                       f"+ 建议 {signal.target_position:.0%} = {projected:.0%} "
                       f"vs 上限 {cap:.0%}"
                       + ("" if ok else "——多基金重仓同一板块，禁止继续加仓")),
        })

    # SELL / HOLD 只做信息记录
    if signal.action == "SELL":
        checks.append({"name": "卖出无风控限制", "passed": True, "detail": "卖出操作不做前置拦截"})

    passed = all(c["passed"] for c in checks)
    return RiskCheckResult(passed=passed, checks=checks)
