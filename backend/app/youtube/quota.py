"""Per-key daily quota tracking persisted in Postgres.

YouTube Data API quota is counted per Google Cloud project per day and resets
at midnight America/Los_Angeles. Every request (even failed ones) costs units,
so usage is recorded *before* each request is sent.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
from zoneinfo import ZoneInfo

import psycopg

log = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")


class QuotaExhausted(Exception):
    """No API key has enough quota left today (or the per-run budget is spent)."""


def key_id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def quota_day() -> dt.date:
    return dt.datetime.now(PACIFIC).date()


class QuotaTracker:
    def __init__(
        self,
        conn: psycopg.Connection,
        keys: list[str],
        daily_limit: int = 10_000,
        reserve: int = 100,
        max_units_per_run: int = 0,
    ):
        if not keys:
            raise QuotaExhausted("No YouTube API keys configured. Set YOUTUBE_API_KEYS in .env")
        if not conn.autocommit:
            raise ValueError("QuotaTracker needs an autocommit connection so usage survives rollbacks")
        self.conn = conn
        self.keys = {key_id(k): k for k in keys}
        self.daily_limit = daily_limit
        self.reserve = reserve
        self.max_units_per_run = max_units_per_run
        self.units_this_run = 0
        self.disabled: set[str] = set()   # invalid / API-not-enabled keys, for this process only

    def _usage(self) -> dict[str, dict]:
        rows = self.conn.execute(
            "SELECT key_id, units_used, exhausted FROM api_quota_usage WHERE usage_date = %s AND key_id = ANY(%s)",
            (quota_day(), list(self.keys)),
        ).fetchall()
        usage = {kid: {"units_used": 0, "exhausted": False} for kid in self.keys}
        for r in rows:
            usage[r["key_id"]] = {"units_used": r["units_used"], "exhausted": r["exhausted"]}
        return usage

    def remaining(self) -> dict[str, int]:
        return {
            kid: 0 if (u["exhausted"] or kid in self.disabled)
            else max(0, self.daily_limit - self.reserve - u["units_used"])
            for kid, u in self._usage().items()
        }

    def pick_key(self, cost: int) -> tuple[str, str]:
        if self.max_units_per_run and self.units_this_run + cost > self.max_units_per_run:
            raise QuotaExhausted(f"Per-run budget of {self.max_units_per_run} units reached")
        remaining = self.remaining()
        # Use the key with the most quota left, so load is spread across keys.
        candidates = sorted(((r, kid) for kid, r in remaining.items() if r >= cost), reverse=True)
        if not candidates:
            raise QuotaExhausted(
                f"All {len(self.keys)} API key(s) are out of quota for {quota_day()} (Pacific). "
                "Collection will resume after the daily reset."
            )
        kid = candidates[0][1]
        return kid, self.keys[kid]

    def record(self, kid: str, cost: int) -> None:
        self.units_this_run += cost
        self.conn.execute(
            """
            INSERT INTO api_quota_usage (key_id, usage_date, units_used, requests)
            VALUES (%s, %s, %s, 1)
            ON CONFLICT (key_id, usage_date) DO UPDATE SET
                units_used = api_quota_usage.units_used + EXCLUDED.units_used,
                requests = api_quota_usage.requests + 1,
                updated_at = now()
            """,
            (kid, quota_day(), cost),
        )

    def mark_exhausted(self, kid: str) -> None:
        log.warning("API key %s reported quotaExceeded; switching key", kid)
        self.conn.execute(
            """
            INSERT INTO api_quota_usage (key_id, usage_date, exhausted) VALUES (%s, %s, TRUE)
            ON CONFLICT (key_id, usage_date) DO UPDATE SET exhausted = TRUE, updated_at = now()
            """,
            (kid, quota_day()),
        )

    def disable(self, kid: str, reason: str) -> None:
        log.error("API key %s disabled for this run: %s", kid, reason)
        self.disabled.add(kid)

    def summary(self) -> list[dict]:
        usage = self._usage()
        remaining = self.remaining()
        return [
            {
                "key_id": kid,
                "date_pacific": str(quota_day()),
                "units_used": usage[kid]["units_used"],
                "remaining": remaining[kid],
                "exhausted": usage[kid]["exhausted"],
            }
            for kid in self.keys
        ]
