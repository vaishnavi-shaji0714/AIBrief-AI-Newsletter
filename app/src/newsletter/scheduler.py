from __future__ import annotations

import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from newsletter.collector import collect
from newsletter.config import get_settings
from newsletter.housekeeping import purge_old_signup_events
from newsletter.pipeline import discard_expired, run_pipeline
from newsletter.sending import send_approved

log = logging.getLogger(__name__)
_scheduler: BackgroundScheduler | None = None


def _safe(name: str, func) -> None:
    try:
        result = func()
        if result is not None:
            log.info("%s finished: %s", name, result)
    except Exception:
        log.exception("%s failed", name)


def _collect_then_draft() -> str:
    """Collect first so the 05:30 draft always sees fresh items."""
    collect()
    return run_pipeline()


def start_scheduler() -> BackgroundScheduler:
    global _scheduler
    if _scheduler is not None:
        return _scheduler

    settings = get_settings()
    now = datetime.now(settings.tzinfo)
    scheduler = BackgroundScheduler(timezone=settings.tzinfo, daemon=True)

    scheduler.add_job(
        lambda: _safe("collect", collect),
        IntervalTrigger(hours=2),
        id="collect",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=600,
        next_run_time=now + timedelta(seconds=15),
    )
    scheduler.add_job(
        lambda: _safe("pipeline", _collect_then_draft),
        CronTrigger(
            hour=settings.pipeline_hour,
            minute=settings.pipeline_minute,
            timezone=settings.tzinfo,
        ),
        id="pipeline",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        lambda: _safe("discard", discard_expired),
        CronTrigger(
            hour=settings.discard_hour,
            minute=settings.discard_minute,
            timezone=settings.tzinfo,
        ),
        id="discard",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        lambda: _safe("send", send_approved),
        CronTrigger(minute="*/5", timezone=settings.tzinfo),
        id="send",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )
    scheduler.add_job(
        lambda: _safe("purge-signup-events", purge_old_signup_events),
        CronTrigger(hour=3, minute=15, timezone=settings.tzinfo),
        id="purge-signup-events",
        max_instances=1,
        coalesce=True,
    )

    scheduler.start()
    _scheduler = scheduler
    log.info("Scheduler started in %s", settings.tz)
    return scheduler


def shutdown_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
