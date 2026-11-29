"""Ad publisher API: publish ad videos to YouTube, from the admin's computer
(default) or from a Cloudflare R2 bucket (optional, only when R2_* is configured).

Every route except /config, /login and the Google redirect needs the admin
session returned by /login (`Authorization: Bearer <token>`).
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from collections import defaultdict, deque
from typing import Literal, Optional
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from ..config import get_settings
from ..publisher import oauth, service
from ..publisher.r2 import MAX_YOUTUBE_BYTES, R2Error, R2NotFound, R2Store, video_content_type
from ..publisher.security import check_password, decrypt, issue_session, verify_session

log = logging.getLogger(__name__)
settings = get_settings()

# --- login throttling (per process): 5 wrong passwords per IP per 5 minutes ---
_FAIL_WINDOW, _FAIL_LIMIT = 300, 5
_failures: dict[str, deque] = defaultdict(deque)
_failures_lock = threading.Lock()


def _throttled(ip: str, record: bool = False) -> bool:
    now = time.time()
    with _failures_lock:
        attempts = _failures[ip]
        while attempts and attempts[0] < now - _FAIL_WINDOW:
            attempts.popleft()
        if record:
            attempts.append(now)
        return len(attempts) >= _FAIL_LIMIT


def require_admin(authorization: Optional[str] = Header(None)) -> None:
    if not settings.publisher_auth_configured:
        raise HTTPException(503, "The ad publisher is not set up. Add PUBLISHER_ADMIN_PASSWORD and "
                                 "PUBLISHER_SECRET_KEY to .env and restart the backend.")
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not verify_session(settings, token.strip()):
        raise HTTPException(401, "Sign in to continue.")


router = APIRouter(prefix="/api/publisher", tags=["ad publisher"])
admin = APIRouter(dependencies=[Depends(require_admin)])


def _store() -> R2Store:
    try:
        return R2Store(settings)
    except R2Error as exc:
        raise HTTPException(503, str(exc))


def _upload_out(u: dict | None) -> dict | None:
    if not u:
        return None
    vid = u.get("youtube_video_id")
    return {**u, "youtube_url": f"https://www.youtube.com/watch?v={vid}" if vid else None,
            "studio_url": f"https://studio.youtube.com/video/{vid}/edit" if vid else None}


# ---------------------------------------------------------------------- #
# sign-in
# ---------------------------------------------------------------------- #
class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@router.get("/config")
def public_config():
    """Tells the page whether to show the sign-in form or the setup instructions. No secrets."""
    return {"auth_configured": settings.publisher_auth_configured}


@router.post("/login")
def login(payload: LoginRequest, request: Request):
    if not settings.publisher_auth_configured:
        raise HTTPException(503, "The ad publisher is not set up. Add PUBLISHER_ADMIN_PASSWORD and "
                                 "PUBLISHER_SECRET_KEY to .env and restart the backend.")
    ip = request.client.host if request.client else "unknown"
    if _throttled(ip):
        raise HTTPException(429, "Too many wrong passwords. Wait a few minutes and try again.")
    if not check_password(settings, payload.password):
        _throttled(ip, record=True)
        raise HTTPException(401, "Wrong password.")
    token, expires = issue_session(settings)
    return {"token": token, "expires_at": dt.datetime.fromtimestamp(expires, dt.timezone.utc)}


# ---------------------------------------------------------------------- #
# status
# ---------------------------------------------------------------------- #
@admin.get("/status")
def status():
    account = service.get_account()
    return {
        "r2": {"configured": settings.r2_configured, "bucket": settings.r2_bucket or None,
               "prefix": settings.r2_key_prefix or None},
        "google": {"configured": settings.google_oauth_configured,
                   "redirect_uri": settings.google_oauth_redirect_uri},
        "youtube": {
            "connected": bool(account),
            "needs_reauth": bool(account and account["needs_reauth"]),
            "channel_id": account and account["channel_id"],
            "channel_title": account and account["channel_title"],
            "channel_thumbnail": account and account["channel_thumbnail"],
            "channel_url": account and f"https://www.youtube.com/channel/{account['channel_id']}",
            "connected_at": account and account["connected_at"],
        },
        "defaults": {"privacy_status": settings.publisher_default_privacy
                     if settings.publisher_default_privacy in service.PRIVACY_STATUSES else "private"},
        "categories": [{"id": k, "name": v} for k, v in service.CATEGORIES.items()],
        "runner_enabled": settings.publisher_runner_enabled,
    }


# ---------------------------------------------------------------------- #
# videos in Cloudflare R2
# ---------------------------------------------------------------------- #
@admin.get("/videos")
def list_videos():
    store = _store()
    try:
        videos, truncated = store.list_videos()
    except R2Error as exc:
        raise HTTPException(502, str(exc))
    latest = service.latest_by_key([v["key"] for v in videos])
    out = []
    for v in videos:
        up = latest.get(v["key"])
        out.append({**v, "name": v["key"][len(store.prefix):],
                    "too_large": v["size"] > MAX_YOUTUBE_BYTES,
                    "upload": _upload_out(up),
                    # True when the published copy is of an older version of this file
                    "changed_since_upload": bool(up and up["status"] == "done" and up["r2_etag"] != v["etag"])})
    return {"bucket": store.bucket, "prefix": store.prefix or None, "truncated": truncated, "videos": out}


@admin.get("/videos/preview")
def preview_video(key: str = Query(..., max_length=1024)):
    store = _store()
    if not store.allowed(key):
        raise HTTPException(400, "Not a video in the configured R2 folder.")
    return {"url": store.presign(key, expires=900), "expires_in": 900}


# ---------------------------------------------------------------------- #
# uploads
# ---------------------------------------------------------------------- #
class VideoDetails(BaseModel):
    title: str = Field(max_length=300)
    description: str = Field("", max_length=20000)
    tags: list[str] = Field(default_factory=list, max_length=100)
    category_id: str = "22"
    privacy_status: Literal["private", "unlisted", "public"] = "private"
    publish_at: Optional[dt.datetime] = None
    made_for_kids: bool = False
    contains_synthetic_media: bool = False
    notify_subscribers: bool = True
    allow_duplicate: bool = False


class UploadRequest(VideoDetails):
    """Publish a video that is in Cloudflare R2."""
    key: str = Field(min_length=1, max_length=1024)


class LocalUploadRequest(VideoDetails):
    """Publish a video from the admin's computer; the bytes follow with PUT /uploads/{id}/data."""
    file_name: str = Field(min_length=1, max_length=500)
    size_bytes: int = Field(gt=0)
    content_type: str = Field("", max_length=100)


def _connected_account() -> dict:
    account = service.get_account()
    if not account:
        raise HTTPException(409, "Connect a YouTube channel first.")
    if account["needs_reauth"]:
        raise HTTPException(409, "The YouTube sign-in has expired. Reconnect the channel first.")
    return account


def _details(payload: VideoDetails) -> dict:
    try:
        return service.clean_metadata(payload.title, payload.description, payload.tags, payload.category_id,
                                      payload.privacy_status, payload.publish_at)
    except service.ValidationError as exc:
        raise HTTPException(422, str(exc))


def _already_published(previous: dict | None) -> None:
    if previous:
        raise HTTPException(409, {"code": "already_published",
                                  "message": "This video is already on YouTube.",
                                  "upload": jsonable_encoder(_upload_out(previous))})


@admin.get("/uploads")
def list_uploads(limit: int = Query(100, ge=1, le=500)):
    return [_upload_out(u) for u in service.list_uploads(limit)]


@admin.post("/uploads/local", status_code=201)
def create_local_upload(payload: LocalUploadRequest):
    account = _connected_account()
    meta = _details(payload)
    try:
        name = service.clean_file_name(payload.file_name)
        if payload.size_bytes > MAX_YOUTUBE_BYTES:
            raise service.ValidationError("This file is larger than YouTube's 256 GB limit.")
        service.check_disk_space(settings, payload.size_bytes)
    except service.ValidationError as exc:
        raise HTTPException(422, str(exc))
    if not payload.allow_duplicate:
        _already_published(service.already_published_local(name, payload.size_bytes))
    row = service.create_local_upload(
        name, payload.size_bytes, video_content_type(name, payload.content_type), meta,
        made_for_kids=payload.made_for_kids, contains_synthetic_media=payload.contains_synthetic_media,
        notify_subscribers=payload.notify_subscribers, channel_id=account["channel_id"])
    return _upload_out(row)


@admin.put("/uploads/{upload_id}/data")
async def receive_data(upload_id: int, request: Request, offset: int = Query(..., ge=0)):
    """One piece of the video file (raw bytes), in order. Answers with the upload's new state;
    409 with `received` tells the browser where to continue after an interruption."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > service.MAX_CHUNK_BYTES:
        raise HTTPException(413, "Chunk too large.")
    data = await request.body()
    if len(data) > service.MAX_CHUNK_BYTES:
        raise HTTPException(413, "Chunk too large.")
    try:
        row = await run_in_threadpool(service.store_chunk, settings, upload_id, offset, data)
    except service.NotFound:
        raise HTTPException(404, "Upload not found.")
    except service.OffsetMismatch as exc:
        raise HTTPException(409, {"code": "offset", "message": "Continue from the confirmed position.",
                                  "received": exc.received})
    except service.Conflict as exc:
        raise HTTPException(409, str(exc))
    except service.ValidationError as exc:
        raise HTTPException(400, str(exc))
    return _upload_out(row)


@admin.post("/uploads", status_code=201)
def create_upload(payload: UploadRequest):
    account = _connected_account()
    meta = _details(payload)

    store = _store()
    if not store.allowed(payload.key):
        raise HTTPException(400, "Not a video in the configured R2 folder.")
    try:
        obj = store.head(payload.key)
    except R2NotFound as exc:
        raise HTTPException(404, str(exc))
    except R2Error as exc:
        raise HTTPException(502, str(exc))
    if obj["size"] <= 0:
        raise HTTPException(422, "This file is empty.")
    if obj["size"] > MAX_YOUTUBE_BYTES:
        raise HTTPException(422, "This file is larger than YouTube's 256 GB limit.")

    if not payload.allow_duplicate:
        _already_published(service.already_published(obj["key"], obj["etag"]))
    try:
        row = service.create_upload(
            obj, meta, made_for_kids=payload.made_for_kids,
            contains_synthetic_media=payload.contains_synthetic_media,
            notify_subscribers=payload.notify_subscribers, channel_id=account["channel_id"])
    except service.Conflict as exc:
        raise HTTPException(409, str(exc))
    return _upload_out(row)


@admin.post("/uploads/{upload_id}/cancel")
def cancel_upload(upload_id: int):
    row = service.request_cancel(settings, upload_id)
    if not row:
        raise HTTPException(404, "Upload not found.")
    return _upload_out(row)


@admin.post("/uploads/{upload_id}/retry")
def retry_upload(upload_id: int):
    try:
        row = service.retry_upload(settings, upload_id)
    except service.Conflict as exc:
        raise HTTPException(409, str(exc))
    if not row:
        raise HTTPException(404, "Upload not found.")
    return _upload_out(row)


# ---------------------------------------------------------------------- #
# YouTube channel connection (Google OAuth)
# ---------------------------------------------------------------------- #
@admin.get("/oauth/start")
def oauth_start():
    if not settings.google_oauth_configured:
        raise HTTPException(503, "Google sign-in is not configured. Set GOOGLE_OAUTH_CLIENT_ID and "
                                 "GOOGLE_OAUTH_CLIENT_SECRET in .env.")
    return {"url": oauth.build_auth_url(settings, service.new_oauth_state())}


def _back(**params) -> RedirectResponse:
    resp = RedirectResponse(settings.publisher_return_url + "?" + urlencode(params), status_code=303)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/oauth/callback", include_in_schema=False)
def oauth_callback(code: Optional[str] = None, state: Optional[str] = None, error: Optional[str] = None):
    """Google sends the browser here. There is no admin header on a redirect, so the request is
    trusted only if it carries the one-time `state` that an admin obtained from /oauth/start."""
    if not service.consume_oauth_state(state or ""):
        return _back(oauth_error="This sign-in link has expired. Click Connect again.")
    if error or not code:
        return _back(oauth_error="Google sign-in was cancelled." if error == "access_denied"
                     else f"Google sign-in failed ({error or 'no code'}).")
    try:
        tokens = oauth.exchange_code(settings, code)
        channel = oauth.fetch_channel(tokens["access_token"])
        if not channel:
            oauth.revoke(tokens["refresh_token"])
            return _back(oauth_error="That Google account has no YouTube channel. If it manages a brand "
                                     "channel, pick the brand account on Google's account chooser.")
        old = service.get_account()
        service.save_account(settings, channel, tokens["refresh_token"], tokens.get("scope", ""))
        if old and old["channel_id"] != channel["id"]:
            log.info("Ad publisher: connected channel changed %s -> %s", old["channel_id"], channel["id"])
    except oauth.OAuthError as exc:
        return _back(oauth_error=str(exc))
    except requests.RequestException:
        return _back(oauth_error="Could not reach Google. Try again.")
    except Exception:
        log.exception("OAuth callback failed")
        return _back(oauth_error="Could not save the connection. See the backend log.")
    return _back(connected="1")


@admin.delete("/youtube")
def disconnect_youtube():
    account = service.get_account()
    if account:
        try:
            oauth.revoke(decrypt(settings, account["refresh_token_enc"]))
        except Exception:
            pass                        # revoking is best effort; always forget the local copy
        service.delete_account()
    return {"connected": False}


router.include_router(admin)
