"""硬风控前置检查：确定性规则，任何信号（含 LLM 主张）必须通过。

fail-closed 原则：检查所需数据缺失时按不通过处理，宁可不交易。

限额内降仓（v0.2.19）：加仓建议超出单基/现金/板块任一余量时，不再
一刀切拦截，而是把目标仓位**限制到最小可用余量**——红线原样保留，
建议仍然可执行；余量为零或低于现仓位（执行等于减仓）时才真正拦截。
组合回撤超限是绝对禁令（危机里不做加仓，无 clamp）。
"""
from __future__ import annotations

from dataclasses import dataclass

from .orchestrator import CompositeSignal
from ..config import Settings


@dataclass
class RiskCheckResult:
    passed: bool
    checks: list[dict]
    target_position: float | None = None   # 限额内的最终建议仓位（passed 时由 pipeline 采纳）

    @property
    def summary(self) -> str:
        failed = [c["name"] for c in self.checks if not c["passed"]]
        clamped = [c["name"] for c in self.checks if c.get("clamped")]
        if failed:
            return f"拦截：{'、'.join(failed)}"
        if clamped:
            return f"通过（限额内降仓：{'、'.join(clamped)}）"
        return "通过"


def check(signal: CompositeSignal, settings: Settings,
          current_position: float | None, portfolio_drawdown: float | None,
          portfolio_totals: dict | None = None) -> RiskCheckResult:
    """portfolio_totals（可选，pipeline 查库填充）：{total_position: 组合合计仓位,
    sector: 本基金板块标签, sector_total: 同板块基金合计现仓}。"""
    checks: list[dict] = []
    target = signal.target_position

    if signal.action == "SELL":
        checks.append({"name": "卖出无风控限制", "passed": True, "detail": "卖出操作不做前置拦截"})
        return RiskCheckResult(passed=True, checks=checks)
    if signal.action != "BUY":
        return RiskCheckResult(passed=True, checks=checks)

    # ---- 目标空间约束：每条红线给出「允许的目标仓位上限」----
    # target 语义 = 加仓后的最终仓位（非增量），因此：
    #   单基上限 → allowed = cap；现金/板块 → allowed = 现仓 + (红线 - 现状合计)
    bounds: list[tuple[str, float]] = []      # (约束名, 允许的目标仓位上限)
    veto_reasons: list[tuple[str, str]] = []

    cap_single = settings.max_single_fund_position
    if current_position is None:
        veto_reasons.append(("单基仓位上限", "当前仓位数据缺失，fail-closed"))
    else:
        if current_position > cap_single + 1e-9:
            veto_reasons.append(("单基仓位上限",
                                 f"现仓 {current_position:.0%} 已超上限 {cap_single:.0%}——先减仓再谈加仓"))
        else:
            bounds.append(("单基仓位上限", cap_single))

    if portfolio_drawdown is not None and abs(portfolio_drawdown) >= settings.max_drawdown:
        veto_reasons.append(("组合最大回撤",
                             f"当前回撤 {portfolio_drawdown:.1%} ≥ 阈值 {settings.max_drawdown:.0%}，禁止加仓"))

    cash_base = (portfolio_totals or {}).get("total_position")
    if cash_base is None:
        cash_base = current_position
    if cash_base is None:
        veto_reasons.append(("现金缓冲", "组合仓位数据缺失，fail-closed"))
    else:
        room = (1.0 - settings.cash_buffer) - cash_base   # 可再加的仓位余量
        if room < -1e-9:
            veto_reasons.append(("现金缓冲",
                                 f"组合总仓 {cash_base:.0%} 已达现金缓冲下限 "
                                 f"{settings.cash_buffer:.0%}，无加仓空间——先减仓"))
        else:
            allowed = room + (current_position or 0.0)    # 现仓基础上最多加 room
            bounds.append(("现金缓冲", allowed))

    sector = (portfolio_totals or {}).get("sector")
    sector_total = (portfolio_totals or {}).get("sector_total")
    if sector and settings.max_sector_concentration > 0 and sector_total is not None:
        room = settings.max_sector_concentration - sector_total
        if room < -1e-9:
            veto_reasons.append(("行业集中度",
                                 f"板块「{sector}」合计 {sector_total:.0%} 已超上限 "
                                 f"{settings.max_sector_concentration:.0%}——先减仓再谈加仓"))
        else:
            allowed = room + (current_position or 0.0)
            bounds.append(("行业集中度", allowed))

    # ---- 汇总：允许上限足够 → 原样通过；不足 → clamp 到最紧红线；负余量 → 拦截 ----
    allowed_target = min((r for _, r in bounds), default=target)
    clamped = target > allowed_target + 1e-9

    for name, allowed in bounds:
        entry: dict = {"name": name, "passed": not veto_reasons,
                       "detail": f"允许目标仓位至 {allowed:.0%}"}
        if clamped and allowed < target:
            entry["detail"] = f"建议目标 {target:.0%} 超出{name}允许上限 {allowed:.0%} → 限制为 {allowed:.0%}"
            entry["clamped"] = True
        checks.append(entry)
    for name, reason in veto_reasons:
        checks.append({"name": name, "passed": False, "detail": reason})

    if veto_reasons:
        return RiskCheckResult(passed=False, checks=checks)

    final_target = round(allowed_target, 3) if clamped else target
    return RiskCheckResult(passed=True, checks=checks, target_position=final_target)
