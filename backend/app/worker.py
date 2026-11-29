"""Scheduler process (the `worker` container): runs the pipeline on cron schedules
so the dataset grows every day.  Run: python -m app.worker"""
from __future__ import annotations

import logging
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from .cli import _setup_logging
from .config import get_settings
from .db import JobLocked, apply_schema
from .jobs import run_catalog, run_daily, run_refresh, run_sentiment_job

log = logging.getLogger("worker")


def _safe(name: str, fn):
    def wrapper():
        log.info("Job %s starting", name)
        try:
            result = fn()
            log.info("Job %s finished: %s", name, result)
        except JobLocked as exc:
            log.warning("Job %s skipped: %s", name, exc)
        except Exception:
            log.exception("Job %s failed", name)
    return wrapper


def _sentiment_then_refresh():
    out = run_sentiment_job()
    if out.get("processed"):
        out["refresh"] = run_refresh()
    return out


def main() -> None:
    _setup_logging()
    s = get_settings()
    apply_schema()
    tz = ZoneInfo(s.schedule_timezone)
    sched = BlockingScheduler(timezone=tz, job_defaults={"coalesce": True, "max_instances": 1,
                                                         "misfire_grace_time": 3600})
    sched.add_job(_safe("daily", run_daily), CronTrigger.from_crontab(s.collect_cron, timezone=tz), id="daily")
    sched.add_job(_safe("catalog", run_catalog), CronTrigger.from_crontab(s.catalog_cron, timezone=tz), id="catalog")
    sched.add_job(_safe("sentiment", _sentiment_then_refresh),
                  CronTrigger.from_crontab(s.sentiment_cron, timezone=tz), id="sentiment")
    if s.run_on_start:
        sched.add_job(_safe("daily", run_daily), id="startup")
    for job in sched.get_jobs():
        log.info("Scheduled %-9s next run: %s", job.id, getattr(job, "next_run_time", None) or "on start")
    sched.start()


if __name__ == "__main__":
    main()
