"""APScheduler daily job — weekdays after ASX close, Australia/Sydney."""

import logging
from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import market_tz, settings
from .market_calendar import asx_open

logger = logging.getLogger(__name__)


def _run_scheduled_pipeline() -> None:
    from .services.alerts import alert_on_crash, alert_on_pipeline
    from .services.pipeline import run_daily_pipeline

    if not asx_open(datetime.now(market_tz()).date()):
        logger.info("daily refresh skipped: ASX closed")
        return
    try:
        stats = run_daily_pipeline(trigger="scheduled")
    except Exception as exc:  # noqa: BLE001 — report, then let the scheduler carry on
        logger.exception("scheduled pipeline raised")
        alert_on_crash(exc, "scheduled")
        return
    if stats.get("errors") or stats.get("blocked_sources") or stats.get("skipped"):
        logger.warning("daily update incomplete; check the data runs page")
    alert_on_pipeline(stats, "scheduled")


def start_scheduler() -> BackgroundScheduler:
    tz = market_tz()
    scheduler = BackgroundScheduler(timezone=tz)
    scheduler.add_job(
        _run_scheduled_pipeline,
        CronTrigger(
            day_of_week="mon-fri",
            hour=settings.schedule_hour,
            minute=settings.schedule_minute,
            timezone=tz,
        ),
        id="daily_pipeline",
        max_instances=1,
        misfire_grace_time=3600,
    )
    if settings.enable_backup:
        scheduler.add_job(
            _run_scheduled_backup,
            CronTrigger(hour=settings.backup_hour, minute=settings.backup_minute, timezone=tz),
            id="daily_backup",
            max_instances=1,
            misfire_grace_time=3600,
        )
    scheduler.start()
    logger.info(
        "scheduler started: mon-fri %02d:%02d %s",
        settings.schedule_hour,
        settings.schedule_minute,
        settings.timezone,
    )
    return scheduler


def _run_scheduled_backup() -> None:
    from .services.backup import run_backup

    try:
        run_backup()
    except Exception:  # noqa: BLE001 — a failed backup must not stop the scheduler
        logger.exception("scheduled backup failed")
