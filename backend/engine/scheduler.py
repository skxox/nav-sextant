"""内置每日调度（APScheduler）：可选，替代外部 cron。

接受 AppConfig 或配置提供函数（后者在触发时读取最新生效配置，页面改配置即生效）。
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Callable, Union

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from ..config import AppConfig
from ..db import Database
from .pipeline import Pipeline

logger = logging.getLogger(__name__)

ConfigProvider = Union[AppConfig, Callable[[], AppConfig]]


class DailyScheduler:
    def __init__(self, config_provider: ConfigProvider, db: Database):
        self._provider = config_provider
        self.db = db
        self._scheduler: BackgroundScheduler | None = None

    def _cfg(self) -> AppConfig:
        return self._provider() if callable(self._provider) else self._provider

    def start(self) -> None:
        sch = self._cfg().scheduler
        if not sch.enabled or self._scheduler is not None:
            return
        hour, minute = sch.run_at.split(":")
        self._scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        self._scheduler.add_job(
            self._run_job,
            CronTrigger(day_of_week="mon-fri" if sch.weekdays_only else "*", hour=int(hour), minute=int(minute)),
            id="daily-pipeline",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=14400,  # 错过 18:00 后 4h 内补跑仍有价值（信号次日 15:00 前执行）
        )
        if sch.intraday_enabled:
            ih, im = sch.intraday_run_at.split(":")
            self._scheduler.add_job(
                self._run_intraday_job,
                CronTrigger(day_of_week="mon-fri" if sch.weekdays_only else "*",
                            hour=int(ih), minute=int(im)),
                id="intraday-pipeline",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=1500,  # 14:35 错过后 15:00 前醒来仍补跑（截单前都有价值）
            )
            logger.info("盘中决策调度已启用：%s（15:00 截止前推送加仓/减仓/观望）", sch.intraday_run_at)
        # 自愈安全网：每 5 分钟巡检「该跑没跑」并补跑——机器睡眠错过 CronTrigger、
        # APScheduler 单点失效时，只要进程在窗口内存活即可自愈（实测兜底过真实漏跑）
        self._scheduler.add_job(
            self._safety_net, "interval", minutes=5, id="safety-net", coalesce=True)
        self._scheduler.start()
        logger.info("内置调度器已启动：每%s %s 运行分析流水线",
                    "个交易日" if sch.weekdays_only else "天", sch.run_at)

    def shutdown(self) -> None:
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None
            logger.info("内置调度器已停止")

    def next_run(self) -> str | None:
        """下一次晚间流水线触发时间（ISO），未启用或未运行返回 None。"""
        if self._scheduler is None:
            return None
        job = self._scheduler.get_job("daily-pipeline")
        return job.next_run_time.isoformat() if job and job.next_run_time else None

    def next_intraday_run(self) -> str | None:
        """下一次盘中决策触发时间（ISO），未启用或未运行返回 None。"""
        if self._scheduler is None:
            return None
        job = self._scheduler.get_job("intraday-pipeline")
        return job.next_run_time.isoformat() if job and job.next_run_time else None

    def _run_job(self) -> None:
        logger.info("定时任务触发：%s", datetime.now().strftime("%Y-%m-%d %H:%M"))
        try:
            Pipeline(self._cfg(), self.db).run()
        except Exception:  # noqa: BLE001
            logger.exception("定时流水线执行失败")

    def _run_intraday_job(self) -> None:
        logger.info("盘中决策触发：%s", datetime.now().strftime("%Y-%m-%d %H:%M"))
        try:
            Pipeline(self._cfg(), self.db).run_intraday()
        except Exception:  # noqa: BLE001
            logger.exception("盘中决策执行失败")

    def _safety_net(self, now: datetime | None = None) -> None:
        """巡检补跑：交易日过了触发点但当天没有对应心跳 → 立即补跑。

        覆盖窗口：盘中决策至 14:59（15:00 截单，再跑无意义）；晚间流水线
        至 23:59（信号次日 15:00 前执行前都有效）。机器整个窗口都在睡眠则
        进程同样挂起，属硬件边界（watchdog cron 是另一层兜底）。
        """
        try:
            sch = self._cfg().scheduler
            if not sch.enabled:
                return
            from ..collectors.trading_calendar import is_trading_day
            today = now.date() if now else date.today()
            if not is_trading_day(today):
                return
            t = now.time() if now else datetime.now().time()
            day = today.isoformat()
            ran = lambda statuses: self.db.query(
                f"SELECT 1 FROM pipeline_runs WHERE run_date=? AND status IN ({','.join('?' * len(statuses))}) LIMIT 1",
                (day, *statuses))
            if sch.intraday_enabled:
                ih, im = (int(x) for x in sch.intraday_run_at.split(":"))
                if (ih, im) <= (t.hour, t.minute) <= (14, 59) \
                        and not ran(("intraday_ok", "intraday_partial", "already_done_intraday")):
                    logger.warning("安全网：盘中决策漏跑，立即补跑")
                    self._run_intraday_job()
            ih, im = (int(x) for x in sch.run_at.split(":"))
            if (ih, im) <= (t.hour, t.minute) \
                    and not ran(("ok", "partial", "failed", "already_done")):
                logger.warning("安全网：晚间流水线漏跑，立即补跑")
                self._run_job()
        except Exception:  # noqa: BLE001
            logger.exception("调度安全网巡检失败")
