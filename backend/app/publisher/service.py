"""Upload queue (Postgres table `ad_uploads`) and the runner thread that works through it.

A runner claims one row at a time with FOR UPDATE SKIP LOCKED, so several API
processes can run side by side. Progress and the YouTube session URI are saved
after every chunk: if the process dies, the next runner continues from the last
confirmed byte instead of starting again.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

import psycopg
import requests

from ..db import get_pool
from . import oauth
from .r2 import R2Error, R2Store, is_video_key
from .security import SecretError, decrypt, encrypt
from .uploader import ResumableUpload, UploadCancelled, UploadError, UploadSpec

log = logging.getLogger(__name__)

PRIVACY_STATUSES = ("private", "unlisted", "public")
# YouTube video categories that make sense for brand content (id -> name).
CATEGORIES = {
    "22": "People & Blogs",
    "26": "Howto & Style",
    "24": "Entertainment",
    "1": "Film & Animation",
    "10": "Music",
    "19": "Travel & Events",
    "28": "Science & Technology",
    "27": "Education",
    "25": "News & Politics",
    "17": "Sports",
}
MAX_CHUNK_BYTES = 32 * 1024 * 1024       # largest piece the browser may send in one request
FREE_SPACE_MARGIN = 1024 ** 3            # keep 1 GB of disk free
PUBLIC_COLUMNS = """id, source, file_name, received_bytes,
    r2_key, r2_etag, size_bytes, content_type, title, description, tags, category_id,
    privacy_status, publish_at, made_for_kids, contains_synthetic_media, notify_subscribers, status,
    bytes_sent, attempts, cancel_requested, youtube_video_id, channel_id, error,
    created_at, started_at, finished_at"""


class ValidationError(ValueError):
    pass


class Conflict(Exception):
    pass


class NotFound(Exception):
    pass


class OffsetMismatch(Exception):
    """The browser sent a chunk for the wrong position; `received` is where to continue."""

    def __init__(self, received: int):
        super().__init__(f"expected offset {received}")
        self.received = received


# ---------------------------------------------------------------------- #
# metadata
# ---------------------------------------------------------------------- #
def clean_metadata(title: str, description: str = "", tags: list[str] | None = None, category_id: str = "22",
                   privacy_status: str = "private", publish_at: dt.datetime | None = None,
                   now: dt.datetime | None = None) -> dict:
    """Validate against YouTube's limits before anything is queued, so mistakes surface immediately."""
    title = " ".join((title or "").split())
    if not title:
        raise ValidationError("Enter a title.")
    if len(title) > 100:
        raise ValidationError("The title can be at most 100 characters.")
    description = (description or "").replace("\r\n", "\n").strip()
    if len(description.encode("utf-8")) > 5000:
        raise ValidationError("The description is too long (YouTube allows 5,000 bytes).")
    if re.search(r"[<>]", title) or re.search(r"[<>]", description):
        raise ValidationError("YouTube does not allow the characters < and > in titles or descriptions.")

    clean_tags: list[str] = []
    for tag in tags or []:
        tag = " ".join(tag.split()).strip(",")
        if tag and tag.lower() not in (t.lower() for t in clean_tags):
            if re.search(r"[<>,]", tag):
                raise ValidationError("Tags cannot contain < > or commas.")
            clean_tags.append(tag)
    # YouTube counts quotes around tags with spaces, plus the separating commas.
    if sum(len(t) + (2 if " " in t else 0) for t in clean_tags) + max(0, len(clean_tags) - 1) > 500:
        raise ValidationError("The tags are too long (YouTube allows 500 characters in total).")

    if not re.fullmatch(r"\d{1,3}", category_id or ""):
        raise ValidationError("Unknown category.")
    if privacy_status not in PRIVACY_STATUSES:
        raise ValidationError("Visibility must be private, unlisted or public.")
    if publish_at is not None:
        if publish_at.tzinfo is None:
            raise ValidationError("The scheduled time needs a time zone.")
        if privacy_status != "private":
            raise ValidationError("A scheduled video must be Private until its publish time.")
        if publish_at <= (now or dt.datetime.now(dt.timezone.utc)) + dt.timedelta(minutes=5):
            raise ValidationError("The scheduled time must be at least 5 minutes from now.")
    return {"title": title, "description": description, "tags": clean_tags, "category_id": category_id,
            "privacy_status": privacy_status, "publish_at": publish_at}


def build_video_resource(job: dict) -> dict:
    """The `video` resource sent to videos.insert (part=snippet,status)."""
    snippet = {"title": job["title"], "description": job["description"], "categoryId": job["category_id"]}
    if job["tags"]:
        snippet["tags"] = list(job["tags"])
    status = {"privacyStatus": job["privacy_status"], "selfDeclaredMadeForKids": bool(job["made_for_kids"])}
    if job["contains_synthetic_media"]:
        status["containsSyntheticMedia"] = True
    if job["publish_at"]:
        status["publishAt"] = job["publish_at"].astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"snippet": snippet, "status": status}


# ---------------------------------------------------------------------- #
# database
# ---------------------------------------------------------------------- #
def _rows(query: str, params=None) -> list[dict]:
    with get_pool().connection() as conn:
        return conn.execute(query, params or {}).fetchall()


def _row(query: str, params=None) -> dict | None:
    rows = _rows(query, params)
    return rows[0] if rows else None


def _exec(query: str, params=None) -> int:
    with get_pool().connection() as conn:
        return conn.execute(query, params or {}).rowcount


# --- connected YouTube channel --------------------------------------------
def get_account() -> dict | None:
    return _row("SELECT * FROM publisher_youtube_account WHERE id = 1")


def save_account(settings, channel: dict, refresh_token: str, scopes: str) -> None:
    _exec("""
        INSERT INTO publisher_youtube_account
            (id, channel_id, channel_title, channel_thumbnail, channel_custom_url, refresh_token_enc, scopes)
        VALUES (1, %(id)s, %(title)s, %(thumb)s, %(url)s, %(tok)s, %(scopes)s)
        ON CONFLICT (id) DO UPDATE SET
            channel_id = EXCLUDED.channel_id, channel_title = EXCLUDED.channel_title,
            channel_thumbnail = EXCLUDED.channel_thumbnail, channel_custom_url = EXCLUDED.channel_custom_url,
            refresh_token_enc = EXCLUDED.refresh_token_enc, scopes = EXCLUDED.scopes,
            needs_reauth = FALSE, connected_at = now()
    """, {"id": channel["id"], "title": channel.get("title"), "thumb": channel.get("thumbnail"),
          "url": channel.get("custom_url"), "tok": encrypt(settings, refresh_token), "scopes": scopes})


def delete_account() -> None:
    _exec("DELETE FROM publisher_youtube_account WHERE id = 1")


def mark_reauth() -> None:
    _exec("UPDATE publisher_youtube_account SET needs_reauth = TRUE WHERE id = 1")


# --- OAuth state -------------------------------------------------------------
def new_oauth_state() -> str:
    state = secrets.token_urlsafe(32)
    _exec("DELETE FROM publisher_oauth_states WHERE expires_at < now()")
    _exec("INSERT INTO publisher_oauth_states (state, expires_at) VALUES (%s, now() + interval '10 minutes')",
          (state,))
    return state


def consume_oauth_state(state: str) -> bool:
    return bool(state) and _exec(
        "DELETE FROM publisher_oauth_states WHERE state = %s AND expires_at > now()", (state,)) == 1


# --- uploads -----------------------------------------------------------------
def list_uploads(limit: int = 100) -> list[dict]:
    return _rows(f"SELECT {PUBLIC_COLUMNS} FROM ad_uploads ORDER BY created_at DESC LIMIT %s", (limit,))


def get_upload(upload_id: int) -> dict | None:
    return _row(f"SELECT {PUBLIC_COLUMNS} FROM ad_uploads WHERE id = %s", (upload_id,))


def latest_by_key(keys: list[str]) -> dict[str, dict]:
    """Most relevant upload per R2 key: a finished one wins over later failed attempts."""
    if not keys:
        return {}
    rows = _rows(f"""
        SELECT DISTINCT ON (r2_key) {PUBLIC_COLUMNS} FROM ad_uploads WHERE r2_key = ANY(%s)
        ORDER BY r2_key, (status IN ('queued', 'uploading')) DESC, (status = 'done') DESC, created_at DESC
    """, (keys,))
    return {r["r2_key"]: r for r in rows}


def already_published(key: str, etag: str) -> dict | None:
    return _row(f"""SELECT {PUBLIC_COLUMNS} FROM ad_uploads
                    WHERE r2_key = %s AND r2_etag = %s AND status = 'done'
                    ORDER BY finished_at DESC LIMIT 1""", (key, etag))


def create_upload(obj: dict, meta: dict, *, made_for_kids: bool, contains_synthetic_media: bool,
                  notify_subscribers: bool, channel_id: str) -> dict:
    try:
        return _row(f"""
            INSERT INTO ad_uploads (source, file_name, r2_key, r2_etag, size_bytes, content_type, title,
                                    description, tags,
                                    category_id, privacy_status, publish_at, made_for_kids,
                                    contains_synthetic_media, notify_subscribers, channel_id)
            VALUES ('r2', %(key)s, %(key)s, %(etag)s, %(size)s, %(ctype)s, %(title)s, %(description)s, %(tags)s,
                    %(category_id)s, %(privacy_status)s, %(publish_at)s, %(kids)s, %(synthetic)s,
                    %(notify)s, %(channel)s)
            RETURNING {PUBLIC_COLUMNS}
        """, {"key": obj["key"], "etag": obj["etag"], "size": obj["size"], "ctype": obj["content_type"], **meta,
              "kids": made_for_kids, "synthetic": contains_synthetic_media, "notify": notify_subscribers,
              "channel": channel_id})
    except psycopg.errors.UniqueViolation as exc:
        raise Conflict("This video is already in the upload queue.") from exc


# --- videos sent from the admin's computer -----------------------------------
def local_path(settings, upload_id: int) -> Path:
    """Server-side location of a browser upload. Built from the row id only, never from user input."""
    return settings.publisher_upload_dir / f"{int(upload_id)}.bin"


def remove_local(settings, upload_id: int) -> None:
    try:
        local_path(settings, upload_id).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("Could not delete %s: %s", local_path(settings, upload_id), exc)


def clean_file_name(name: str) -> str:
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    name = re.sub(r"[\x00-\x1f]", "", name)[:255]
    if not name or not is_video_key(name):
        raise ValidationError("Choose a video file (.mp4, .mov, .m4v, .webm, .mkv, .avi …).")
    return name


def check_disk_space(settings, size: int) -> None:
    folder = settings.publisher_upload_dir
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < size + FREE_SPACE_MARGIN:
        raise ValidationError("The server does not have enough free disk space for this video.")


def already_published_local(file_name: str, size: int) -> dict | None:
    return _row(f"""SELECT {PUBLIC_COLUMNS} FROM ad_uploads
                    WHERE source = 'local' AND file_name = %s AND size_bytes = %s AND status = 'done'
                    ORDER BY finished_at DESC LIMIT 1""", (file_name, size))


def create_local_upload(file_name: str, size: int, content_type: str, meta: dict, *, made_for_kids: bool,
                        contains_synthetic_media: bool, notify_subscribers: bool, channel_id: str) -> dict:
    """A row in status 'receiving': the browser now sends the bytes with store_chunk()."""
    return _row(f"""
        INSERT INTO ad_uploads (source, file_name, size_bytes, content_type, title, description, tags,
                                category_id, privacy_status, publish_at, made_for_kids,
                                contains_synthetic_media, notify_subscribers, channel_id, status, heartbeat_at)
        VALUES ('local', %(name)s, %(size)s, %(ctype)s, %(title)s, %(description)s, %(tags)s,
                %(category_id)s, %(privacy_status)s, %(publish_at)s, %(kids)s, %(synthetic)s,
                %(notify)s, %(channel)s, 'receiving', now())
        RETURNING {PUBLIC_COLUMNS}
    """, {"name": file_name, "size": size, "ctype": content_type, **meta, "kids": made_for_kids,
          "synthetic": contains_synthetic_media, "notify": notify_subscribers, "channel": channel_id})


def store_chunk(settings, upload_id: int, offset: int, data: bytes) -> dict:
    """Write one piece of a browser upload. Pieces must arrive in order; when the last one lands
    the upload joins the YouTube queue."""
    row = _row("SELECT id, source, status, size_bytes FROM ad_uploads WHERE id = %s", (upload_id,))
    if not row or row["source"] != "local":
        raise NotFound()
    if row["status"] != "receiving":
        raise Conflict("This upload is no longer waiting for data.")
    if not data:
        raise ValidationError("Empty chunk.")
    path = local_path(settings, upload_id)
    received = path.stat().st_size if path.exists() else 0
    if offset != received:
        raise OffsetMismatch(received)
    if offset + len(data) > row["size_bytes"]:
        raise ValidationError("More data than the file size that was announced.")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "r+b" if received else "wb") as fh:
            fh.seek(offset)                  # writing at an explicit position makes a repeated chunk harmless
            fh.write(data)
    except OSError as exc:
        raise ValidationError(f"The server could not save the video: {exc.strerror or exc}") from exc
    received = offset + len(data)
    return _row(f"""
        UPDATE ad_uploads
        SET received_bytes = %(n)s, heartbeat_at = now(),
            status = CASE WHEN %(n)s >= size_bytes THEN 'queued' ELSE status END
        WHERE id = %(id)s AND status = 'receiving'
        RETURNING {PUBLIC_COLUMNS}
    """, {"n": received, "id": upload_id}) or get_upload(upload_id)


def cleanup_local(settings, abandoned_hours: int = 24, failed_days: int = 7) -> None:
    """Give up on browser uploads nobody finished, and delete files that are no longer needed."""
    stale = _rows("""
        UPDATE ad_uploads SET status = 'failed', finished_at = now(),
               error = 'The video was never fully sent from the browser. Upload it again.'
        WHERE source = 'local' AND status = 'receiving'
          AND coalesce(heartbeat_at, created_at) < now() - make_interval(hours => %s)
        RETURNING id""", (abandoned_hours,))
    for r in stale:
        remove_local(settings, r["id"])
    folder = settings.publisher_upload_dir
    if not folder.is_dir():
        return
    for path in folder.glob("*.bin"):
        if not path.stem.isdigit():
            continue
        row = _row("""SELECT status, finished_at < now() - make_interval(days => %s) AS old
                      FROM ad_uploads WHERE id = %s""", (failed_days, int(path.stem)))
        if not row or row["status"] in ("done", "cancelled") or (row["status"] == "failed" and row["old"]):
            remove_local(settings, int(path.stem))


def request_cancel(settings, upload_id: int) -> dict | None:
    """Waiting uploads are cancelled at once; one being sent to YouTube stops before its next chunk."""
    _exec("""UPDATE ad_uploads SET status = 'cancelled', finished_at = now(), upload_url_enc = NULL
             WHERE id = %s AND status IN ('receiving', 'queued')""", (upload_id,))
    _exec("UPDATE ad_uploads SET cancel_requested = TRUE WHERE id = %s AND status = 'uploading'", (upload_id,))
    row = get_upload(upload_id)
    if row and row["source"] == "local" and row["status"] == "cancelled":
        remove_local(settings, upload_id)
    return row


def retry_upload(settings, upload_id: int) -> dict | None:
    """Put a failed/cancelled upload back in the queue. A failed one keeps its session and resumes."""
    row = get_upload(upload_id)
    if row and row["source"] == "local" and row["status"] in ("failed", "cancelled"):
        path = local_path(settings, upload_id)
        if not path.exists() or path.stat().st_size != row["size_bytes"]:
            raise Conflict("The video is no longer on the server. Choose the file and upload it again.")
    try:
        _exec("""UPDATE ad_uploads
                 SET status = 'queued', error = NULL, attempts = 0, cancel_requested = FALSE, finished_at = NULL,
                     bytes_sent = CASE WHEN status = 'failed' THEN bytes_sent ELSE 0 END
                 WHERE id = %s AND status IN ('failed', 'cancelled')""", (upload_id,))
    except psycopg.errors.UniqueViolation as exc:
        raise Conflict("This video is already in the upload queue.") from exc
    return get_upload(upload_id)


# ---------------------------------------------------------------------- #
# runner
# ---------------------------------------------------------------------- #
class TokenProvider:
    """Access tokens for one refresh token, refreshed shortly before they expire."""

    def __init__(self, settings, refresh_token: str, http=requests):
        self.settings, self.refresh_token, self.http = settings, refresh_token, http
        self._token: str | None = None
        self._expires = 0.0

    def get(self, force_refresh: bool = False) -> str:
        if force_refresh or not self._token or time.time() > self._expires - 120:
            self._token, ttl = oauth.refresh_access_token(self.settings, self.refresh_token, self.http)
            self._expires = time.time() + ttl
        return self._token


class _Stopping(Exception):
    """The API process is shutting down; hand the upload back to the queue."""


class Runner(threading.Thread):
    def __init__(self, settings, poll_seconds: float = 3.0, store_factory=R2Store):
        super().__init__(name="ad-publisher", daemon=True)
        self.settings, self.poll_seconds, self.store_factory = settings, poll_seconds, store_factory
        self.http = requests.Session()
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        log.info("Ad publisher runner started")
        next_cleanup = 0.0
        while not self._halt.is_set():
            try:
                if time.time() >= next_cleanup:
                    next_cleanup = time.time() + 600
                    cleanup_local(self.settings)
                job = self.claim()
            except Exception:
                log.exception("Ad publisher: could not read the upload queue")
                job = None
                self._halt.wait(15)
            if job:
                self.process(job)
            else:
                self._halt.wait(self.poll_seconds)

    def claim(self) -> dict | None:
        return _row("""
            UPDATE ad_uploads
            SET status = 'uploading', attempts = attempts + 1,
                started_at = coalesce(started_at, now()), heartbeat_at = now()
            WHERE id = (
                SELECT id FROM ad_uploads
                WHERE status = 'queued'
                   OR (status = 'uploading' AND heartbeat_at < now() - make_interval(mins => %(stale)s))
                ORDER BY created_at
                LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING *
        """, {"stale": self.settings.publisher_stale_minutes})

    # ------------------------------------------------------------------ #
    def _finish(self, job_id: int, status: str, error: str | None = None, video_id: str | None = None) -> None:
        _exec("""UPDATE ad_uploads
                 SET status = %(status)s, error = %(error)s, finished_at = now(),
                     youtube_video_id = coalesce(%(video)s, youtube_video_id),
                     bytes_sent = CASE WHEN %(status)s = 'done' THEN size_bytes ELSE bytes_sent END,
                     upload_url_enc = CASE WHEN %(status)s = 'failed' THEN upload_url_enc END
                 WHERE id = %(id)s AND status = 'uploading'""",
              {"id": job_id, "status": status, "error": error and error[:1000], "video": video_id})
        if status in ("done", "cancelled"):
            remove_local(self.settings, job_id)      # the server copy is no longer needed

    def _source(self, job: dict):
        """Returns read_range(start, end) for the job's video, after checking it is still intact."""
        s = self.settings
        if job["source"] == "local":
            path = local_path(s, job["id"])
            if not path.exists() or path.stat().st_size != job["size_bytes"]:
                raise UploadError("The video is no longer on the server. Upload it again.")

            def read_local(start: int, end: int) -> bytes:
                with open(path, "rb") as fh:
                    fh.seek(start)
                    return fh.read(end - start + 1)
            return read_local

        store = self.store_factory(s)
        head = store.head(job["r2_key"])
        if head["etag"] != job["r2_etag"] or head["size"] != job["size_bytes"]:
            raise UploadError("The file in R2 was replaced after this upload was queued. Upload it again.")
        return lambda start, end: store.read_range(job["r2_key"], start, end, job["r2_etag"])

    def process(self, job: dict) -> None:
        s, jid = self.settings, job["id"]
        log.info("Ad upload %s: '%s' (%s, %d bytes, attempt %d)", jid, job["title"], job["file_name"],
                 job["size_bytes"], job["attempts"])

        def beat() -> None:
            _exec("UPDATE ad_uploads SET heartbeat_at = now() WHERE id = %s AND status = 'uploading'", (jid,))

        def checkpoint() -> None:
            if self._halt.is_set():
                raise _Stopping()
            row = _row("""UPDATE ad_uploads SET heartbeat_at = now() WHERE id = %s
                          RETURNING status, cancel_requested""", (jid,))
            if not row or row["status"] != "uploading" or row["cancel_requested"]:
                raise UploadCancelled()

        def on_progress(sent: int) -> None:
            _exec("""UPDATE ad_uploads SET bytes_sent = %s, heartbeat_at = now()
                     WHERE id = %s AND status = 'uploading'""", (sent, jid))

        def on_session(url: str | None) -> None:
            _exec("UPDATE ad_uploads SET upload_url_enc = %s WHERE id = %s",
                  (encrypt(s, url) if url else None, jid))

        def sleep(seconds: float) -> None:
            beat()
            if self._halt.wait(seconds):
                raise _Stopping()

        try:
            if job["attempts"] > s.publisher_max_attempts:
                raise UploadError(f"Gave up after {s.publisher_max_attempts} attempts. "
                                  f"Last progress: {job['bytes_sent']} of {job['size_bytes']} bytes.")
            account = get_account()
            if not account:
                raise UploadError("No YouTube channel is connected.")
            if account["needs_reauth"]:
                raise UploadError("The YouTube sign-in has expired. Reconnect the channel, then retry.")
            read_range = self._source(job)

            session_url = None
            if job["upload_url_enc"]:
                try:
                    session_url = decrypt(s, job["upload_url_enc"])
                except SecretError:
                    session_url = None          # cannot resume; a new session starts from byte 0
            tokens = TokenProvider(s, decrypt(s, account["refresh_token_enc"]), self.http)
            upload = ResumableUpload(
                self.http, tokens.get, read_range,
                UploadSpec(total=job["size_bytes"], content_type=job["content_type"],
                           metadata=build_video_resource(job), notify_subscribers=job["notify_subscribers"]),
                chunk_size=max(1, s.publisher_chunk_mb) * 1024 * 1024, session_url=session_url,
                on_session=on_session, on_progress=on_progress, checkpoint=checkpoint, sleep=sleep)
            video = upload.run()
            self._finish(jid, "done", video_id=video.get("id"))
            log.info("Ad upload %s finished: https://www.youtube.com/watch?v=%s", jid, video.get("id"))
        except UploadCancelled:
            self._finish(jid, "cancelled")
            log.info("Ad upload %s cancelled", jid)
        except _Stopping:
            _exec("""UPDATE ad_uploads SET status = 'queued', attempts = greatest(attempts - 1, 0)
                     WHERE id = %s AND status = 'uploading'""", (jid,))
            log.info("Ad upload %s paused for shutdown; it resumes when the API starts again", jid)
        except oauth.ReauthRequired as exc:
            mark_reauth()
            self._finish(jid, "failed", str(exc))
        except (UploadError, R2Error, oauth.OAuthError, SecretError) as exc:
            self._finish(jid, "failed", str(exc))
            log.warning("Ad upload %s failed: %s", jid, exc)
        except Exception:
            log.exception("Ad upload %s crashed", jid)
            self._finish(jid, "failed", "Unexpected error. See the backend log for details, then retry.")


_runner: Runner | None = None


def start_runner(settings) -> None:
    global _runner
    if _runner is None and settings.publisher_runner_enabled and settings.publisher_auth_configured:
        _runner = Runner(settings)
        _runner.start()


def stop_runner(timeout: float = 10.0) -> None:
    global _runner
    if _runner is not None:
        _runner.stop()
        _runner.join(timeout)
        _runner = None
