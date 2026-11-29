"""Thin YouTube Data API v3 client with quota accounting, key rotation and
exponential-backoff retries. Official API only (no page scraping)."""
from __future__ import annotations

import logging
import random
import time

import requests

from .quota import QuotaExhausted, QuotaTracker

log = logging.getLogger(__name__)

API_BASE = "https://www.googleapis.com/youtube/v3"

# Quota cost per call (https://developers.google.com/youtube/v3/determine_quota_cost)
COSTS = {
    "search": 100,
    "videos": 1,
    "channels": 1,
    "playlistItems": 1,
    "commentThreads": 1,
    "comments": 1,
}

QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded"}
BAD_KEY_REASONS = {"keyInvalid", "keyExpired", "accessNotConfigured", "ipRefererBlocked", "API_KEY_INVALID"}
RETRY_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError", "processingFailure", "internalError"}
NOT_FOUND_REASONS = {"videoNotFound", "commentThreadNotFound", "channelNotFound", "playlistNotFound", "notFound"}
RETRY_STATUS = {429, 500, 502, 503, 504}


class YouTubeError(Exception):
    def __init__(self, status: int, reason: str, message: str):
        super().__init__(f"HTTP {status} {reason}: {message}")
        self.status, self.reason, self.message = status, reason, message


class CommentsDisabled(YouTubeError):
    pass


class NotFound(YouTubeError):
    pass


def _error_reason(resp: requests.Response) -> tuple[str, str]:
    try:
        err = resp.json().get("error", {})
        errors = err.get("errors") or [{}]
        reason = errors[0].get("reason") or ""
        if reason in ("", "badRequest"):
            # newer error format (e.g. invalid key) carries the reason in error.details
            for d in err.get("details") or []:
                if d.get("reason"):
                    reason = d["reason"]
                    break
        return reason or err.get("status", ""), err.get("message", resp.text[:300])
    except ValueError:
        return "", resp.text[:300]


class YouTubeClient:
    def __init__(
        self,
        tracker: QuotaTracker,
        session: requests.Session | None = None,
        max_retries: int = 6,
        timeout: float = 30.0,
        max_backoff: float = 64.0,
    ):
        self.tracker = tracker
        self.session = session or requests.Session()
        self.max_retries = max_retries
        self.timeout = timeout
        self.max_backoff = max_backoff

    def _backoff(self, attempt: int, why: str) -> int:
        if attempt >= self.max_retries:
            raise YouTubeError(0, "retriesExhausted", why)
        delay = min(self.max_backoff, 2 ** attempt) + random.uniform(0, 1)
        log.warning("Retrying in %.1fs (attempt %d/%d): %s", delay, attempt + 1, self.max_retries, why)
        time.sleep(delay)
        return attempt + 1

    def request(self, resource: str, params: dict) -> dict:
        cost = COSTS[resource]
        attempt = 0
        while True:
            kid, key = self.tracker.pick_key(cost)
            self.tracker.record(kid, cost)
            try:
                resp = self.session.get(
                    f"{API_BASE}/{resource}", params={**params, "key": key}, timeout=self.timeout
                )
            except requests.RequestException as exc:
                attempt = self._backoff(attempt, f"network error: {exc}")
                continue

            if resp.status_code == 200:
                return resp.json()

            reason, message = _error_reason(resp)
            if reason in QUOTA_REASONS:
                self.tracker.mark_exhausted(kid)
                continue
            if reason in BAD_KEY_REASONS or (resp.status_code == 400 and "API key not valid" in message):
                self.tracker.disable(kid, f"{reason}: {message}")
                if len(self.tracker.disabled) == len(self.tracker.keys):
                    raise QuotaExhausted("Every configured API key is invalid or the API is not enabled")
                continue
            if reason == "commentsDisabled":
                raise CommentsDisabled(resp.status_code, reason, message)
            if resp.status_code == 404 or reason in NOT_FOUND_REASONS:
                raise NotFound(resp.status_code, reason, message)
            if resp.status_code in RETRY_STATUS or reason in RETRY_REASONS:
                attempt = self._backoff(attempt, f"HTTP {resp.status_code} {reason}")
                continue
            raise YouTubeError(resp.status_code, reason, message)

    # ---- endpoint wrappers -------------------------------------------------
    def channel_by_handle(self, handle: str) -> dict | None:
        data = self.request("channels", {"part": "snippet,contentDetails", "forHandle": handle})
        items = data.get("items") or []
        return items[0] if items else None

    def playlist_items(self, playlist_id: str, page_token: str | None = None) -> dict:
        params = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50}
        if page_token:
            params["pageToken"] = page_token
        return self.request("playlistItems", params)

    def search_videos(
        self,
        query: str,
        page_token: str | None = None,
        max_results: int = 50,
        order: str = "relevance",
        published_after: str | None = None,
        region_code: str | None = "PK",
    ) -> dict:
        params = {"part": "snippet", "q": query, "type": "video", "maxResults": max_results, "order": order}
        if region_code:
            params["regionCode"] = region_code
        if published_after:
            params["publishedAfter"] = published_after
        if page_token:
            params["pageToken"] = page_token
        return self.request("search", params)

    def videos(self, ids: list[str]) -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(ids), 50):
            data = self.request("videos", {"part": "snippet,statistics", "id": ",".join(ids[i:i + 50]), "maxResults": 50})
            out.extend(data.get("items") or [])
        return out

    def comment_threads(self, video_id: str, page_token: str | None = None, order: str = "time") -> dict:
        params = {
            "part": "snippet,replies",
            "videoId": video_id,
            "maxResults": 100,
            "order": order,
            "textFormat": "plainText",
        }
        if page_token:
            params["pageToken"] = page_token
        return self.request("commentThreads", params)

    def comment_replies(self, parent_id: str, page_token: str | None = None) -> dict:
        params = {"part": "snippet", "parentId": parent_id, "maxResults": 100, "textFormat": "plainText"}
        if page_token:
            params["pageToken"] = page_token
        return self.request("comments", params)
