"""YouTube resumable upload (videos.insert), fed from any byte-range source.

Protocol: https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
  1. POST the video metadata           -> 200 + `Location` (the session URI)
  2. PUT chunks with `Content-Range`   -> 308 + `Range` while incomplete, 200/201 + video when done
  3. After any failure, PUT `Content-Range: bytes */TOTAL` to ask how much arrived, continue from there
  4. 404 on the session URI = session expired -> start again from byte 0

The file is never held in memory or on disk: each chunk is read from the source
(Cloudflare R2) and sent straight on, so memory use is one chunk.
"""
from __future__ import annotations

import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Callable

import requests

log = logging.getLogger(__name__)

UPLOAD_ENDPOINT = "https://www.googleapis.com/upload/youtube/v3/videos"
CHUNK_MULTIPLE = 256 * 1024             # chunks must be a multiple of 256 KB (except the last)
RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError", "internalError"}

FRIENDLY_ERRORS = {
    "quotaExceeded": "Today's YouTube API upload quota for this Google Cloud project is used up. "
                     "It resets at midnight US Pacific time.",
    "dailyLimitExceeded": "Today's YouTube API quota for this Google Cloud project is used up.",
    "uploadLimitExceeded": "This YouTube channel has reached its upload limit. Try again in 24 hours.",
    "youtubeSignupRequired": "The connected Google account has no YouTube channel. Create one, then reconnect.",
    "insufficientPermissions": "The connected account did not grant permission to upload. Reconnect the channel.",
    "forbidden": "YouTube refused the upload for this account (forbidden).",
    "invalidTitle": "YouTube rejected the title.",
    "invalidDescription": "YouTube rejected the description.",
    "invalidTags": "YouTube rejected the tags.",
    "invalidCategoryId": "YouTube rejected the category.",
    "invalidPublishAt": "YouTube rejected the scheduled publish time.",
    "invalidVideoMetadata": "YouTube rejected the video details.",
    "accessNotConfigured": "YouTube Data API v3 is not enabled in the Google Cloud project of the OAuth client.",
}


class UploadError(Exception):
    """Permanent failure; `str(exc)` is safe to show to the user."""

    def __init__(self, message: str, reason: str = "", status: int = 0):
        super().__init__(message)
        self.reason, self.status = reason, status


class UploadCancelled(Exception):
    pass


class _Transient(Exception):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class _SessionExpired(Exception):
    pass


@dataclass
class UploadSpec:
    total: int
    content_type: str
    metadata: dict                       # the `video` resource: {"snippet": {...}, "status": {...}}
    notify_subscribers: bool = True


def _noop(*_args) -> None:
    return None


def _parse_error(resp) -> tuple[str, str]:
    try:
        err = resp.json().get("error", {})
        if isinstance(err, str):
            return err, err
        reason = ((err.get("errors") or [{}])[0].get("reason")) or err.get("status", "")
        return reason, err.get("message") or ""
    except (ValueError, AttributeError):
        return "", (getattr(resp, "text", "") or "")[:300]


class ResumableUpload:
    def __init__(
        self,
        http,                                             # requests.Session-like: .request(method, url, **kw)
        get_token: Callable[[bool], str],                 # get_token(force_refresh) -> access token
        read_range: Callable[[int, int], bytes],          # inclusive byte range from the source
        spec: UploadSpec,
        *,
        chunk_size: int = 8 * 1024 * 1024,
        session_url: str | None = None,                   # resume an earlier session
        on_session: Callable[[str | None], None] = _noop,  # persist / clear the session URI
        on_progress: Callable[[int], None] = _noop,       # bytes confirmed by YouTube
        checkpoint: Callable[[], None] = _noop,           # called before each chunk; raise to stop
        max_retries: int = 8,
        max_backoff: float = 64.0,
        timeout=(10, 300),
        sleep: Callable[[float], None] = time.sleep,
    ):
        if chunk_size <= 0 or chunk_size % CHUNK_MULTIPLE:
            raise ValueError("chunk_size must be a positive multiple of 256 KB")
        if spec.total <= 0:
            raise ValueError("cannot upload an empty file")
        self.http, self.get_token, self.read_range, self.spec = http, get_token, read_range, spec
        self.chunk_size, self.session_url = chunk_size, session_url
        self.on_session, self.on_progress, self.checkpoint = on_session, on_progress, checkpoint
        self.max_retries, self.max_backoff, self.timeout, self.sleep = max_retries, max_backoff, timeout, sleep

    # ------------------------------------------------------------------ #
    # one HTTP attempt
    # ------------------------------------------------------------------ #
    def _attempt(self, method: str, url: str, *, headers: dict | None = None, in_session: bool = True, **kwargs):
        resp = None
        for force_refresh in (False, True):
            token = self.get_token(force_refresh)
            try:
                resp = self.http.request(method, url, headers={**(headers or {}), "Authorization": f"Bearer {token}"},
                                         timeout=self.timeout, **kwargs)
            except requests.RequestException as exc:
                raise _Transient(f"network error: {exc}") from exc
            if resp.status_code != 401:
                break                                    # 401 once: refresh the token and try again
        status = resp.status_code
        if status in (200, 201, 308):
            return resp
        reason, message = _parse_error(resp)
        if status == 404 and in_session:
            raise _SessionExpired()
        if status in RETRY_STATUS or reason in RETRY_REASONS:
            retry_after = resp.headers.get("Retry-After")
            raise _Transient(f"HTTP {status} {reason}".strip(),
                             float(retry_after) if retry_after and retry_after.isdigit() else None)
        if status == 401:
            raise UploadError("YouTube rejected the saved sign-in. Reconnect the channel.", "authError", status)
        raise UploadError(FRIENDLY_ERRORS.get(reason) or message or f"YouTube returned HTTP {status}", reason, status)

    def _pause(self, attempt: int, exc: _Transient) -> None:
        delay = exc.retry_after if exc.retry_after is not None else min(self.max_backoff, 2 ** attempt)
        delay = min(delay, 300) + random.uniform(0, 1)
        log.warning("Upload: retrying in %.1fs (attempt %d/%d): %s", delay, attempt, self.max_retries, exc)
        self.sleep(delay)

    def _retrying(self, fn):
        attempt = 0
        while True:
            try:
                return fn()
            except _Transient as exc:
                attempt += 1
                if attempt > self.max_retries:
                    raise UploadError(f"YouTube kept failing ({exc}). Try again later.") from exc
                self._pause(attempt, exc)

    # ------------------------------------------------------------------ #
    # protocol steps
    # ------------------------------------------------------------------ #
    def _start(self) -> None:
        def call():
            return self._attempt(
                "POST", UPLOAD_ENDPOINT, in_session=False,
                params={"uploadType": "resumable", "part": "snippet,status",
                        "notifySubscribers": "true" if self.spec.notify_subscribers else "false"},
                headers={"X-Upload-Content-Length": str(self.spec.total),
                         "X-Upload-Content-Type": self.spec.content_type},
                json=self.spec.metadata)

        resp = self._retrying(call)
        location = resp.headers.get("Location")
        if not location:
            raise UploadError("YouTube did not open an upload session.")
        self.session_url = location
        self.on_session(location)

    @staticmethod
    def _received(resp) -> int:
        """Bytes YouTube has stored, from a 308's `Range: bytes=0-N` header (absent = nothing yet)."""
        m = re.fullmatch(r"bytes=0-(\d+)", (resp.headers.get("Range") or "").strip())
        return int(m.group(1)) + 1 if m else 0

    def _query(self) -> tuple[int, dict | None]:
        """Ask the session how far it got. Returns (offset, finished video or None)."""
        resp = self._retrying(lambda: self._attempt(
            "PUT", self.session_url,
            headers={"Content-Length": "0", "Content-Range": f"bytes */{self.spec.total}"}))
        if resp.status_code in (200, 201):
            return self.spec.total, resp.json()
        return self._received(resp), None

    def _send_chunks(self, offset: int) -> dict:
        total, stalls = self.spec.total, 0
        while offset < total:
            self.checkpoint()
            end = min(offset + self.chunk_size, total) - 1
            data = self.read_range(offset, end)
            if len(data) != end - offset + 1:
                raise UploadError("Cloudflare R2 returned fewer bytes than requested; the file may have changed.")
            try:
                resp = self._attempt("PUT", self.session_url, data=data, headers={
                    "Content-Type": self.spec.content_type,
                    "Content-Range": f"bytes {offset}-{end}/{total}"})
            except _Transient as exc:
                stalls += 1
                if stalls > self.max_retries:
                    raise UploadError(f"The upload kept being interrupted ({exc}). Try again later.") from exc
                self._pause(stalls, exc)
                offset, video = self._query()        # never resend blindly: ask what arrived
                if video is not None:
                    return video
                self.on_progress(offset)
                continue
            if resp.status_code in (200, 201):
                return resp.json()
            received = self._received(resp)
            if received > offset:
                stalls = 0
            else:
                stalls += 1
                if stalls > self.max_retries:
                    raise UploadError("YouTube is not accepting the video data. Try again later.")
            offset = received
            self.on_progress(offset)
        offset, video = self._query()
        if video is None:
            raise UploadError("YouTube received every byte but did not confirm the video.")
        return video

    # ------------------------------------------------------------------ #
    def run(self) -> dict:
        """Upload (or finish uploading) the file. Returns the created YouTube video resource."""
        restarts = 0
        while True:
            try:
                if self.session_url:
                    offset, video = self._query()
                    if video is not None:
                        return video
                    self.on_progress(offset)
                else:
                    self._start()
                    offset = 0
                return self._send_chunks(offset)
            except _SessionExpired:
                restarts += 1
                if restarts > 2:
                    raise UploadError("YouTube keeps expiring the upload session. Try again later.")
                log.warning("Upload session expired; starting again from the beginning")
                self.session_url = None
                self.on_session(None)
                self.on_progress(0)
