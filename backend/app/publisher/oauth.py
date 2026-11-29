"""Google OAuth 2.0 for the YouTube channel the ads are published to.

Uploading needs a user's consent (API keys cannot upload). We ask for:
  youtube.upload    upload videos
  youtube.readonly  read the channel's name, to show which channel is connected
"""
from __future__ import annotations

from urllib.parse import urlencode

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
SCOPES = [UPLOAD_SCOPE, "https://www.googleapis.com/auth/youtube.readonly"]
TIMEOUT = 20


class OAuthError(Exception):
    pass


class ReauthRequired(OAuthError):
    """The stored refresh token no longer works; the channel must be connected again."""


def build_auth_url(settings, state: str) -> str:
    return AUTH_URL + "?" + urlencode({
        "client_id": settings.google_oauth_client_id,
        "redirect_uri": settings.google_oauth_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",       # we need a refresh token
        "prompt": "consent",            # ...and Google only returns one when consent is shown
        "state": state,
    })


def _token_request(data: dict, http) -> dict:
    try:
        resp = http.post(TOKEN_URL, data=data, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise OAuthError(f"Could not reach Google: {exc}") from exc
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code != 200:
        code = body.get("error", "")
        detail = body.get("error_description") or code or f"HTTP {resp.status_code}"
        if code == "invalid_grant":
            raise ReauthRequired("Google no longer accepts the saved sign-in (it was revoked or expired). "
                                 "Reconnect the YouTube channel.")
        if code == "invalid_client":
            raise OAuthError("Google rejected GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET.")
        raise OAuthError(f"Google sign-in failed: {detail}")
    return body


def exchange_code(settings, code: str, http=requests) -> dict:
    """Authorization code -> {access_token, refresh_token, expires_in, scope}."""
    body = _token_request({
        "code": code,
        "client_id": settings.google_oauth_client_id,
        "client_secret": settings.google_oauth_client_secret,
        "redirect_uri": settings.google_oauth_redirect_uri,
        "grant_type": "authorization_code",
    }, http)
    if not body.get("refresh_token"):
        raise OAuthError("Google did not return a refresh token. Remove this app's access at "
                         "myaccount.google.com/permissions and connect again.")
    if UPLOAD_SCOPE not in (body.get("scope") or "").split():
        raise OAuthError("Permission to upload videos was not granted. Connect again and tick every box.")
    return body


def refresh_access_token(settings, refresh_token: str, http=requests) -> tuple[str, int]:
    body = _token_request({
        "refresh_token": refresh_token,
        "client_id": settings.google_oauth_client_id,
        "client_secret": settings.google_oauth_client_secret,
        "grant_type": "refresh_token",
    }, http)
    return body["access_token"], int(body.get("expires_in", 3600))


def revoke(token: str, http=requests) -> None:
    """Best effort: the local copy is deleted whether or not Google answers."""
    try:
        http.post(REVOKE_URL, data={"token": token}, timeout=TIMEOUT)
    except requests.RequestException:
        pass


def fetch_channel(access_token: str, http=requests) -> dict | None:
    """The signed-in account's YouTube channel, or None if it has no channel."""
    try:
        resp = http.get(CHANNELS_URL, params={"part": "snippet", "mine": "true"},
                        headers={"Authorization": f"Bearer {access_token}"}, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise OAuthError(f"Could not reach YouTube: {exc}") from exc
    if resp.status_code != 200:
        try:
            message = resp.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = f"HTTP {resp.status_code}"
        raise OAuthError(f"YouTube did not return the channel: {message}")
    items = resp.json().get("items") or []
    if not items:
        return None
    sn = items[0].get("snippet", {})
    thumbs = sn.get("thumbnails", {})
    return {"id": items[0]["id"], "title": sn.get("title"), "custom_url": sn.get("customUrl"),
            "thumbnail": (thumbs.get("default") or thumbs.get("medium") or {}).get("url")}
