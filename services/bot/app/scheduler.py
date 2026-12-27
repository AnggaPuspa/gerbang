"""APScheduler wiring: health monitor and the 30-second routine tick."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import TIMEZONE, Settings
from app.monitor import alerts
from app.monitor.bridge import read_bridge
from app.monitor.health import check_bridge_report, run_health_checks

logger = logging.getLogger(__name__)

HEALTH_JOB_ID = "health_monitor"
ROUTINE_TICK_JOB_ID = "routine_tick"
LMS_SYNC_JOB_ID = "lms_sync"
LMS_KEEPALIVE_JOB_ID = "lms_keepalive"
KEEPALIVE_JITTER_SECONDS = 300

JOB_DEFAULTS: dict[str, Any] = {
    "coalesce": True,
    "max_instances": 1,
    "misfire_grace_time": 900,
}


async def health_job(application: Any) -> None:
    """Non-LLM health check; alerts only on failure/recovery (Req 10.6-10.9)."""
    try:
        data = application.bot_data
        settings: Settings = data["settings"]
        results = await run_health_checks(
            data["hindsight"], settings.drive_mcp_health_url, settings.ingest_stuck_minutes
        )
        if settings.bridge_db_path:
            report = await asyncio.to_thread(
                read_bridge, settings.bridge_db_path, settings.ingest_stuck_minutes
            )
            results = [*results, *check_bridge_report(report)]

        async def send(text: str) -> object:
            return await application.bot.send_message(
                chat_id=settings.allowed_user_id, text=text
            )

        await alerts.process_results(
            data["store"],
            results,
            send,
            cooldown_minutes=settings.alert_cooldown_minutes,
            now=datetime.now().astimezone(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("health job failed: %s", type(exc).__name__)


async def routine_tick(application: Any) -> None:
    """Drive the routine engine; failures never reach the scheduler."""
    try:
        await application.bot_data["routine_engine"].tick()
    except Exception as exc:  # noqa: BLE001
        logger.error("routine tick failed: %s", type(exc).__name__)


async def lms_sync_job(application: Any) -> None:
    """Periodic LMS sync; failures never reach the scheduler."""
    try:
        await application.bot_data["lms_sync"].run_once()
    except Exception as exc:  # noqa: BLE001
        logger.error("lms sync job failed: %s", type(exc).__name__)


async def lms_keepalive_job(application: Any) -> None:
    """Token keepalive; failures never reach the scheduler."""
    try:
        settings: Settings = application.bot_data["settings"]
        await application.bot_data["lms_sync"].keepalive(settings.alert_cooldown_minutes)
    except Exception as exc:  # noqa: BLE001
        logger.error("lms keepalive job failed: %s", type(exc).__name__)


def build_scheduler(application: Any, settings: Settings) -> AsyncIOScheduler:
    """Create the scheduler and register jobs (not started)."""
    scheduler = AsyncIOScheduler(timezone=TIMEZONE, job_defaults=dict(JOB_DEFAULTS))
    scheduler.add_job(
        health_job,
        CronTrigger.from_crontab(settings.healthcheck_cron, timezone=TIMEZONE),
        args=[application],
        id=HEALTH_JOB_ID,
        replace_existing=True,
    )
    scheduler.add_job(
        routine_tick,
        IntervalTrigger(seconds=30),
        args=[application],
        id=ROUTINE_TICK_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    if settings.lms.enabled and application.bot_data.get("lms_sync") is not None:
        scheduler.add_job(
            lms_sync_job,
            IntervalTrigger(minutes=settings.lms.sync_interval_minutes, timezone=TIMEZONE),
            args=[application],
            id=LMS_SYNC_JOB_ID,
            replace_existing=True,
            next_run_time=datetime.now(ZoneInfo(TIMEZONE)) + timedelta(seconds=20),
        )
    if settings.lms.keepalive_active and application.bot_data.get("lms_sync") is not None:
        scheduler.add_job(
            lms_keepalive_job,
            IntervalTrigger(
                hours=settings.lms.keepalive_interval_hours,
                jitter=KEEPALIVE_JITTER_SECONDS,
                timezone=TIMEZONE,
            ),
            args=[application],
            id=LMS_KEEPALIVE_JOB_ID,
            replace_existing=True,
        )
    return scheduler
