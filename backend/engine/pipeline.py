"""每日分析流水线（扇出/合并模式）。

流程：交易日校验 → 数据刷新 → 逐基金「并行 Agent 分析 → 置信度加权合并
→ Bull/Bear 辩论与风控审核 → 硬风控前置 → 入库」→ 告警触达。

- Agent 层并发执行（ThreadPoolExecutor）：消息面 LLM 调用与其他量化 Agent 并行
- LLM 失败 fail-closed 回退；辩论层只能让信号更保守
- 单只基金失败不影响其他基金；信号按交易日幂等（重复运行不产生重复记录）
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

import pandas as pd

from ..agents.base import AgentOutput, AnalysisContext
from ..agents.risk_agent import RiskAgent
from ..agents.sentiment import SentimentAgent
from ..agents.technical import TechnicalAgent
from ..agents.valuation_agent import ValuationAgent
from ..collectors.fund_data import fetch_fund_holdings, fetch_fund_nav
from ..collectors.market_data import fetch_cls_telegraph, fetch_index_ohlcv, fetch_index_valuation, fetch_market_news
from ..collectors.trading_calendar import is_trading_day, last_trading_day
from ..config import AppConfig, FundSpec
from ..contracts import SignalModel, RiskCheckModel, AgentOutputModel, DebateResultModel
from ..db import Database
from ..factors.market_regime import apply_regime_modifier, compute_regime
from ..factors.momentum import compute_momentum
from ..factors.nav_estimate import estimate_nav
from ..factors.valuation import compute_valuation
from ..llm.client import LLMClient, LLMError
from ..notify import ActionContext, Notifier
from .debate import run_debate
from .orchestrator import synthesize
from .portfolio import portfolio_drawdown
from .risk_control import check
from .guards import data_guard, extreme_mode_guard, min_trade_guard, whipsaw_guard

logger = logging.getLogger(__name__)


def action_context(db: Database) -> ActionContext:
    """推送/待办的操作参数现态：fund_position 持仓 + 组合市值（份额×最新官方净值）。"""
    positions: dict[str, float | None] = {}
    value = 0.0
    for r in db.query("SELECT fund_code, position, shares FROM fund_position"):
        positions[r["fund_code"]] = float(r["position"]) if r["position"] is not None else None
        if r["shares"]:
            nav = db.query(
                "SELECT nav FROM fund_nav WHERE fund_code=? AND nav IS NOT NULL "
                "ORDER BY trade_date DESC LIMIT 1", (r["fund_code"],))
            if nav and nav[0]["nav"]:
                value += float(r["shares"]) * float(nav[0]["nav"])
    return ActionContext(positions=positions, portfolio_value=value or None)


class Pipeline:
    def __init__(self, config: AppConfig, db: Database):
        self.config = config
        self.db = db
        llm = None
        if config.llm.api_key_resolved:
            try:
                llm = LLMClient(config.llm)
            except LLMError as e:
                logger.warning("LLM 初始化失败，消息面 Agent 将回退: %s", e)
        self.llm = llm
        self.agents = [
            TechnicalAgent(),
            ValuationAgent(),
            SentimentAgent(llm=llm, fallback_enabled=config.llm.fallback_enabled,
                           samples=config.llm.sentiment_samples),
            RiskAgent(),
        ]
        self.notifier = Notifier(config.notifications)

    # ---------- 数据入库 ----------
    def refresh_data(self) -> dict[str, pd.DataFrame]:
        nav_frames: dict[str, pd.DataFrame] = {}
        for fund in self.config.funds:
            nav_df = fetch_fund_nav(fund.code)
            nav_frames[fund.code] = nav_df
            if not nav_df.empty:
                self.db.upsert_nav([
                    (fund.code, r.trade_date, float(r.nav) if pd.notna(r.nav) else None,
                     float(r.accumulated_nav) if pd.notna(r.accumulated_nav) else None)
                    for r in nav_df.itertuples()
                ])
            holdings = fetch_fund_holdings(fund.code)
            if not holdings.empty:
                self.db.upsert_holdings([
                    (fund.code, r.report_date, r.stock_code, r.stock_name, float(r.weight))
                    for r in holdings.itertuples()
                ])

        # 基准指数 + 估值专用指数（行业估值切换）都要采集
        for idx_code in ({f.benchmark_index for f in self.config.funds}
                         | {f.effective_valuation_index() for f in self.config.funds}):
            ohlcv_df = fetch_index_ohlcv(idx_code)
            if not ohlcv_df.empty:
                self.db.upsert_index_ohlcv([
                    (idx_code, r.trade_date,
                     float(r.open) if pd.notna(r.open) else None,
                     float(r.high) if pd.notna(r.high) else None,
                     float(r.low) if pd.notna(r.low) else None,
                     float(r.close) if pd.notna(r.close) else None,
                     float(r.volume) if pd.notna(r.volume) else None)
                    for r in ohlcv_df.itertuples()
                ])
            val_df = fetch_index_valuation(idx_code)
            if not val_df.empty:
                self.db.upsert_index([
                    (idx_code, r.trade_date, None,
                     float(r.pe) if pd.notna(r.pe) else None,
                     float(r.pb) if pd.notna(r.pb) else None,
                     float(r.pe_percentile) if pd.notna(getattr(r, "pe_percentile", None)) else None,
                     float(r.pb_percentile) if pd.notna(getattr(r, "pb_percentile", None)) else None)
                    for r in val_df.itertuples()
                ])

        news_df = fetch_market_news("股市")
        frames = [df for df in (news_df, fetch_cls_telegraph()) if not df.empty]
        if frames:
            merged = pd.concat(frames).drop_duplicates(subset=["title"])
            self.db.insert_news([
                (r.published, r.title, r.content, r.source) for r in merged.itertuples()
            ])
        return nav_frames

    # ---------- Agent 并行扇出 ----------
    def _run_agents(self, ctx: AnalysisContext) -> dict[str, AgentOutput]:
        outputs: dict[str, AgentOutput] = {}
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent") as pool:
            futures = {pool.submit(agent.analyze, ctx): agent for agent in self.agents}
            for fut in as_completed(futures):
                agent = futures[fut]
                try:
                    outputs[agent.name] = fut.result()
                except Exception as e:  # noqa: BLE001
                    logger.error("%s Agent 异常: %s", agent.name, e)
                    outputs[agent.name] = AgentOutput(
                        agent=agent.name, score=0.0, direction="HOLD", confidence=0.05,
                        summary=f"Agent 异常: {e}", fallback_used=True)
        return outputs

    def _build_context(self, fund: FundSpec, news: list[dict],
                       index_change_override: float | None = None
                       ) -> tuple[AnalysisContext, pd.DataFrame, object, pd.DataFrame]:
        nav_rows = self.db.get_nav_history(fund.code)
        nav_history = pd.DataFrame([{"trade_date": r["trade_date"], "nav": r["nav"]} for r in nav_rows])
        holdings_rows = self.db.query(
            "SELECT * FROM fund_holdings WHERE fund_code=? ORDER BY report_date DESC LIMIT 10", (fund.code,))
        holdings = pd.DataFrame([dict(r) for r in holdings_rows])
        index_close = pd.DataFrame([
            {"trade_date": r["trade_date"], "close": r["close"]}
            for r in self.db.query(
                "SELECT trade_date, close FROM index_daily WHERE index_code=? AND close IS NOT NULL ORDER BY trade_date",
                (fund.benchmark_index,))
        ])
        index_val = pd.DataFrame([
            {"trade_date": r["trade_date"], "pe": r["pe"], "pb": r["pb"], "close": r["close"],
             "pe_percentile": r["pe_percentile"], "pb_percentile": r["pb_percentile"]}
            for r in self.db.query(
                "SELECT trade_date, pe, pb, close, pe_percentile, pb_percentile "
                "FROM index_daily WHERE index_code=? ORDER BY trade_date",
                (fund.effective_valuation_index(),))
        ])
        momentum = compute_momentum(nav_history, tuple(self.config.settings.momentum_windows),
                                    self.config.settings.momentum_windows_weights)
        valuation = compute_valuation(index_val, self.config.settings.valuation_percentile_window)
        nav_est = estimate_nav(nav_history, holdings, index_close,
                               strategy=fund.effective_est_strategy())
        live = index_change_override if index_change_override is not None else (
            nav_est.estimated_change_pct if nav_est else None)
        return AnalysisContext(
            fund_code=fund.code, fund_name=fund.name, nav_history=nav_history,
            momentum=momentum, valuation=valuation, news=news,
            index_change_pct=live,
            index_valuation_df=index_val,
        ), nav_history, nav_est, index_close

    # ---------- 单基金分析 ----------
    def analyze_fund(self, fund: FundSpec, trade_date: str, news: list[dict],
                     index_change_override: float | None = None,
                     save_mode: str = "signals") -> SignalModel:
        ctx, nav_history, nav_est, index_close = self._build_context(fund, news, index_change_override)
        outputs = self._run_agents(ctx)

        # 因子 IC 检验驱动的权重调整（默认关闭；检验复用生产同款因子函数）
        ic_adjustments: dict[str, dict] = {}
        if self.config.settings.ic_weighting_enabled:
            try:
                from .factor_eval import evaluate_all_factors, ic_weight_adjustments
                reports = evaluate_all_factors(
                    nav_history, ctx.get("index_valuation_df"),
                    tuple(self.config.settings.momentum_windows),
                    tuple(self.config.settings.momentum_windows_weights),
                    self.config.settings.valuation_percentile_window)
                ic_adjustments = {a: adj.to_dict() for a, adj in
                                  ic_weight_adjustments(reports, self.config.settings.ic_min_samples).items()}
            except Exception as e:  # noqa: BLE001
                logger.warning("IC 调权计算失败（%s），本次不调整: %s", fund.code, e)

        signal = synthesize(fund.code, fund.name, trade_date, outputs, self.config.settings,
                            ic_adjustments=ic_adjustments)

        # 市场状态保守修正（熊市收紧买入阈值、压缩目标仓位；牛市/震荡不干预）
        regime = compute_regime(index_close)
        if regime.state != "unknown":
            signal.action, signal.target_position, _, regime_note = apply_regime_modifier(
                signal.action, signal.target_position,
                self.config.settings.thresholds.buy, signal.composite_score, regime)
            if regime_note:
                signal.reasons.append(regime_note)

        # Bull/Bear 辩论 + 风控审核层（非 HOLD 信号触发）
        if self.llm is not None and self.config.llm.debate_enabled and signal.action != "HOLD":
            debate = run_debate(self.llm, self.config.llm, signal, self.config.debate)
            signal.action = debate.final_action
            if not debate.agree:
                signal.target_position = 0.0
                signal.reasons.append(f"[debate] 风控审核否决：{debate.judge_reasoning}")
        else:
            from .debate import DebateResult
            debate = DebateResult(triggered=False, final_action=signal.action)

        # 硬风控前置（数据缺失时 BUY fail-closed）；组合/板块口径现态一并算好
        pos_rows = self.db.query("SELECT position FROM fund_position WHERE fund_code=?", (fund.code,))
        current_position = float(pos_rows[0]["position"]) if pos_rows else None
        portfolio_dd = portfolio_drawdown(self.db, nav_history) if current_position is not None else None
        totals = self._portfolio_totals(fund)
        risk_result = check(signal, self.config.settings, current_position, portfolio_dd,
                            portfolio_totals=totals)
        if not risk_result.passed:
            signal.target_position = 0.0
        elif risk_result.target_position is not None:
            # 限额内降仓：风控把目标仓位压到各红线余量的最小值，建议仍可执行
            signal.target_position = risk_result.target_position

        # 末端信号守卫（风控通过后依次）：极端行情保守模式（危机不接飞刀）
        # → 数据质量守门（原料不新鲜）→ 最小交易幅度 → 抖动抑制
        if risk_result.passed:
            signal.action, signal.target_position, signal.reasons = extreme_mode_guard(
                self.db, trade_date, fund.code, signal.action, signal.target_position,
                signal.reasons, fund.benchmark_index,
                self.config.settings.extreme_drop_5d, self.config.settings.extreme_vol_20d)
            signal.action, signal.target_position, signal.reasons = data_guard(
                self.db, trade_date, fund.code, signal.action, signal.target_position,
                signal.reasons, self.config.settings.data_guard_nav_lag)
            signal.action, signal.target_position, signal.reasons = min_trade_guard(
                self.db, trade_date, fund.code, signal.action, signal.target_position,
                signal.reasons, self.config.settings.min_trade_change)
        signal.action, signal.target_position, signal.reasons = whipsaw_guard(
            self.db, trade_date, fund.code, signal.action, signal.target_position,
            signal.reasons, self.config.settings.whipsaw_cooldown_days)

        # 入库
        for out in outputs.values():
            self.db.save_agent_log(out.to_log_record(trade_date, fund.code))
        self.db.save_agent_log({
            "trade_date": trade_date, "fund_code": fund.code, "agent": "debate",
            "score": 0.0, "direction": signal.action, "confidence": debate.confidence,
            "summary": (f"辩论{'维持' if debate.agree else '否决'}信号 → {signal.action}"
                        f"（{debate.rounds_used} 轮）；"
                        f"{debate.judge_reasoning or debate.unavailable_reason}"),
            "fallback_used": int(bool(debate.unavailable_reason) and debate.unavailable_reason != "debate_disabled"),
            "detail_json": json.dumps({
                "bull": debate.bull_points, "bear": debate.bear_points,
                "rounds": debate.rounds, "rounds_used": debate.rounds_used,
                "triggered": debate.triggered, "agree": debate.agree,
                "final_action": debate.final_action, "confidence": debate.confidence,
                "judge_reasoning": debate.judge_reasoning,
                "unavailable_reason": debate.unavailable_reason,
            }, ensure_ascii=False),
            "data_quality": 1.0,
        })
        if save_mode == "signals":
            self.db.save_signal({
                "trade_date": trade_date, "fund_code": fund.code, "action": signal.action,
                "target_position": signal.target_position, "composite_score": signal.composite_score,
                "score_technical": outputs["technical"].score, "score_valuation": outputs["valuation"].score,
                "score_sentiment": outputs["sentiment"].score, "score_risk": outputs["risk"].score,
                "reasons_json": json.dumps(signal.reasons, ensure_ascii=False),
                "risk_checks_json": json.dumps(risk_result.checks, ensure_ascii=False),
            })
        else:  # intraday：与正式信号分表（口径不同——盘中决策按当日净值成交）
            self.db.save_intraday_signal({
                "trade_date": trade_date, "fund_code": fund.code, "action": signal.action,
                "target_position": signal.target_position, "composite_score": signal.composite_score,
                "est_change_pct": index_change_override,
                "reasons_json": json.dumps(signal.reasons, ensure_ascii=False),
            })

        return SignalModel(
            trade_date=trade_date, fund_code=fund.code, fund_name=fund.name,
            action=signal.action, target_position=signal.target_position,
            composite_score=signal.composite_score,
            risk_passed=risk_result.passed, risk_summary=risk_result.summary,
            risk_checks=[RiskCheckModel(**c) for c in risk_result.checks],
            reasons=signal.reasons,
            agents={k: AgentOutputModel(**v.to_dict()) for k, v in outputs.items()},
            debate=DebateResultModel(
                triggered=debate.triggered, agree=debate.agree,
                final_action=debate.final_action, confidence=debate.confidence,
                bull_points=debate.bull_points, bear_points=debate.bear_points,
                rounds=debate.rounds, rounds_used=debate.rounds_used,
                judge_reasoning=debate.judge_reasoning,
                unavailable_reason=debate.unavailable_reason,
            ),
            nav_estimate=nav_est.__dict__ if nav_est else None,
        )

    # ---------- 主入口 ----------
    def _action_context(self) -> ActionContext:
        return action_context(self.db)

    def _portfolio_totals(self, fund: FundSpec) -> dict:
        """风控组合口径现态：组合合计仓位 + 本基金板块（非空时）的同板块合计现仓。"""
        rows = self.db.query(
            "SELECT fund_code, position FROM fund_position WHERE position IS NOT NULL")
        pos_by_fund = {r["fund_code"]: float(r["position"]) for r in rows}
        sector = (fund.sector or "").strip()
        sector_total = (sum(pos_by_fund.get(f.code, 0.0) for f in self.config.funds
                            if (f.sector or "").strip() == sector)
                        if sector else None)
        return {"total_position": sum(pos_by_fund.values()) or None,
                "sector": sector or None,
                "sector_total": sector_total}


    def run(self, force: bool = False) -> list[SignalModel]:
        today = date.today()
        if not is_trading_day(today):
            logger.info("%s 非交易日，跳过流水线", today)
            self.db.log_run("skipped_non_trading_day")  # 跳过也是心跳：证明调度活着
            return []
        trade_date = last_trading_day(today).strftime("%Y-%m-%d")

        if not force:
            existing = self.db.query("SELECT COUNT(*) AS n FROM signals WHERE trade_date=?", (trade_date,))
            if existing[0]["n"] >= len(self.config.funds):
                logger.info("%s 信号已存在，跳过（force=True 可强制重跑）", trade_date)
                self.db.log_run("already_done", trade_date=trade_date)
                return self._existing_signals(trade_date)

        logger.info("流水线开始：%s（LLM=%s, model=%s）", trade_date,
                    "启用" if self.llm else "未配置", self.config.llm.model_name or self.config.llm.model)
        self.refresh_data()
        news = [dict(r) for r in self.db.query(
            "SELECT published, title, content, source FROM news_items ORDER BY published DESC LIMIT 20")]

        results: list[SignalModel] = []
        for fund in self.config.funds:
            try:
                results.append(self.analyze_fund(fund, trade_date, news))
            except Exception as e:  # noqa: BLE001
                logger.exception("基金 %s 分析失败: %s", fund.code, e)
        self.notifier.send(
            [s for s in results if s.action in ("BUY", "SELL") or not s.risk_passed],
            ctx=self._action_context())
        # 失败的基金在循环里被捕获且不入 results：ok = 成功数，fail = 余数
        ok = len(results)
        fails = len(self.config.funds) - ok
        status = "ok" if fails == 0 else ("failed" if ok == 0 else "partial")
        self.db.log_run(status, trade_date=trade_date, ok_count=ok, fail_count=fails)
        try:
            from .backup import backup_database
            backup_database(self.db, self.config.scheduler.backup_keep_days)
        except Exception as e:  # noqa: BLE001
            logger.warning("数据库备份失败: %s", e)
        logger.info("流水线完成：%d 只基金", len(results))
        return results

    def _live_change(self, fund: FundSpec) -> float | None:
        """盘中实时涨跌预估（按基金类型策略：指数基金基准全暴露 / 主动前十大加权）。"""
        try:
            from ..collectors.intraday import estimate_intraday
            est = estimate_intraday(self.db, fund.code, fund.name, fund.benchmark_index,
                                    None, None, strategy=fund.effective_est_strategy())
            return est.estimated_change_pct
        except Exception as e:  # noqa: BLE001
            logger.warning("基金 %s 实时涨跌获取失败: %s", fund.code, e)
            return None

    def run_intraday(self, force: bool = False) -> list[SignalModel]:
        """盘中决策：交易日 15:00 截止前运行（T-1 数据 + 实时指数涨跌 → 今日操作）。

        与晚间正式运行分离：不写 signals 表（复盘口径 T+1 入场不适用盘中
        当日成交），落 intraday_signals 并立即推送「加仓/减仓/观望」。
        """
        today = date.today()
        if not is_trading_day(today):
            logger.info("盘中决策：%s 非交易日，跳过", today)
            self.db.log_run("skipped_non_trading_day_intraday")
            return []
        trade_date = today.isoformat()
        if not force:
            done = self.db.query(
                "SELECT COUNT(*) AS n FROM intraday_signals WHERE trade_date=?", (trade_date,))
            if done[0]["n"] >= len(self.config.funds):
                logger.info("盘中决策 %s 已生成，跳过（force=True 重新生成）", trade_date)
                self.db.log_run("already_done_intraday")
                return []

        news = [dict(r) for r in self.db.query(
            "SELECT published, title, content, source FROM news_items ORDER BY published DESC LIMIT 20")]
        results: list[SignalModel] = []
        for fund in self.config.funds:
            try:
                results.append(self.analyze_fund(
                    fund, trade_date, news,
                    index_change_override=self._live_change(fund), save_mode="intraday"))
            except Exception as e:  # noqa: BLE001
                logger.exception("盘中决策 %s 分析失败: %s", fund.code, e)
        self.notifier.send_intraday(results, ctx=self._action_context())
        ok = len(results)
        self.db.log_run("intraday_ok" if ok == len(self.config.funds) else "intraday_partial",
                        trade_date=trade_date, ok_count=ok,
                        fail_count=len(self.config.funds) - ok)
        logger.info("盘中决策完成：%d 只基金", ok)
        return results

    def _existing_signals(self, trade_date: str) -> list[SignalModel]:
        """已运行过的交易日：从库中重建信号视图（幂等）。"""
        rows = self.db.query("SELECT * FROM signals WHERE trade_date=?", (trade_date,))
        names = {f.code: f.name for f in self.config.funds}
        return rebuild_signal_views(self.db, rows, names)


def rebuild_signal_views(db: Database, rows: list, fund_names: dict[str, str] | None = None
                         ) -> list[SignalModel]:
    """signals 表行 → 完整 SignalModel（agents/debate 从 agent_logs 联查重建）。

    /api/pipeline/run 幂等路径与 /api/signals/latest 共用：页面刷新后
    逐轮辩论与 Agent 评分与实时运行结果完全一致，而不是空壳。
    """
    fund_names = fund_names or {}
    out: list[SignalModel] = []
    for r in rows:
        code = r["fund_code"]
        logs = db.query("SELECT * FROM agent_logs WHERE trade_date=? AND fund_code=?",
                        (r["trade_date"], code))
        agents: dict[str, AgentOutputModel] = {}
        debate = DebateResultModel()
        for log in logs:
            detail = json.loads(log["detail_json"] or "{}")
            if log["agent"] == "debate":
                debate = _rebuild_debate(log, detail)
            else:
                agents[log["agent"]] = AgentOutputModel(
                    agent=log["agent"], score=log["score"] or 0.0,
                    direction=log["direction"] or "HOLD",
                    confidence=log["confidence"] if log["confidence"] is not None else 0.5,
                    summary=log["summary"] or "",
                    fallback_used=bool(log["fallback_used"]),
                    data_quality=log["data_quality"] if log["data_quality"] is not None else 1.0,
                    detail=detail if isinstance(detail, dict) else {},
                )
        checks = [RiskCheckModel(**c) for c in json.loads(r["risk_checks_json"] or "[]")]
        out.append(SignalModel(
            trade_date=r["trade_date"], fund_code=code,
            fund_name=fund_names.get(code, code),
            action=r["action"], target_position=r["target_position"] or 0.0,
            composite_score=r["composite_score"] or 0.0,
            risk_passed=all(c.passed for c in checks),
            risk_summary="（历史信号）",
            risk_checks=checks,
            reasons=json.loads(r["reasons_json"] or "[]"),
            agents=agents, debate=debate,
        ))
    return out


def _rebuild_debate(log, detail: dict) -> DebateResultModel:
    """debate 日志行 → DebateResultModel。新版 detail_json 含全量字段；
    旧版（本改动前写入）从 summary 模板反解。"""
    summary = log["summary"] or ""
    if "agree" in detail:  # 新格式：全量字段已入库
        agree = bool(detail["agree"])
        judge = detail.get("judge_reasoning", "")
    else:  # 旧行：summary = "辩论维持/否决信号 → X（N 轮）；{judge}"
        agree = "否决" not in summary
        judge = summary.split("）；", 1)[1] if "）；" in summary else ""
    return DebateResultModel(
        triggered=bool(detail.get("triggered")),
        agree=agree,
        final_action=detail.get("final_action") or log["direction"] or "HOLD",
        confidence=detail.get("confidence", log["confidence"] if log["confidence"] is not None else 0.5),
        bull_points=detail.get("bull") or [], bear_points=detail.get("bear") or [],
        rounds=detail.get("rounds") or [], rounds_used=detail.get("rounds_used") or 0,
        judge_reasoning=judge,
        unavailable_reason=detail.get("unavailable_reason", ""),
    )
