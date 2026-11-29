"""Database helpers: short-lived connections for jobs, a pool for the API."""
from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import get_settings

log = logging.getLogger(__name__)

MATERIALIZED_VIEWS = [
    "mv_item_summary",
    "mv_brand_summary",
    "mv_item_monthly",
    "mv_brand_monthly",
    "mv_item_aspects",
    "mv_brand_aspects",
]

_pool: ConnectionPool | None = None


def connect(autocommit: bool = False) -> psycopg.Connection:
    """New connection with dict rows. Use as `with connect() as conn:` (commits on success)."""
    return psycopg.connect(get_settings().database_url, row_factory=dict_row, autocommit=autocommit)


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            get_settings().database_url,
            min_size=1,
            max_size=10,
            kwargs={"row_factory": dict_row, "autocommit": True},
            open=True,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def apply_schema() -> None:
    sql = get_settings().schema_path.read_text(encoding="utf-8")
    with connect(autocommit=True) as conn:
        conn.execute(sql)
    log.info("Schema applied")


def refresh_summaries() -> dict[str, float]:
    """Refresh every materialized view without blocking readers."""
    import time

    timings: dict[str, float] = {}
    with connect(autocommit=True) as conn:
        for mv in MATERIALIZED_VIEWS:
            t0 = time.perf_counter()
            conn.execute(f"REFRESH MATERIALIZED VIEW CONCURRENTLY {mv}")
            timings[mv] = round(time.perf_counter() - t0, 3)
            log.info("Refreshed %s in %.2fs", mv, timings[mv])
    return timings


class JobLocked(Exception):
    """Another process is already running this job."""


@contextmanager
def job_lock(name: str) -> Iterator[None]:
    """Cross-process mutex (Postgres advisory lock) so the worker and a manual CLI run never overlap."""
    with connect(autocommit=True) as conn:
        got = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s)) AS ok", (name,)).fetchone()["ok"]
        if not got:
            raise JobLocked(f"Job '{name}' is already running in another process")
        try:
            yield
        finally:
            conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (name,))


@contextmanager
def run_logged(job: str) -> Iterator[dict]:
    """Record a job run in run_log. Yields a stats dict the job can fill in."""
    stats: dict = {}
    with connect(autocommit=True) as conn:
        run_id = conn.execute(
            "INSERT INTO run_log (job) VALUES (%s) RETURNING id", (job,)
        ).fetchone()["id"]
    try:
        yield stats
    except Exception as exc:
        with connect(autocommit=True) as conn:
            conn.execute(
                "UPDATE run_log SET finished_at = now(), status = 'failed', stats = %s, error = %s WHERE id = %s",
                (json.dumps(stats, default=str), repr(exc)[:2000], run_id),
            )
        raise
    status = stats.pop("_status", "ok")
    with connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE run_log SET finished_at = now(), status = %s, stats = %s WHERE id = %s",
            (status, json.dumps(stats, default=str), run_id),
        )
