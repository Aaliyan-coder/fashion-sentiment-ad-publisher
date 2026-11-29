"""Admin sessions for the publisher and encryption of secrets stored in Postgres.

Everything is derived from PUBLISHER_SECRET_KEY, so nothing here works (and
the publisher API answers 503) until that and PUBLISHER_ADMIN_PASSWORD are set.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken


class SecretError(Exception):
    """A stored secret could not be decrypted (PUBLISHER_SECRET_KEY changed)."""


def _derive(settings, purpose: bytes) -> bytes:
    return hmac.new(settings.publisher_secret_key.encode(), purpose, hashlib.sha256).digest()


def _fernet(settings) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(_derive(settings, b"publisher/token-encryption")))


def encrypt(settings, plaintext: str) -> str:
    return _fernet(settings).encrypt(plaintext.encode()).decode()


def decrypt(settings, ciphertext: str) -> str:
    try:
        return _fernet(settings).decrypt(ciphertext.encode()).decode()
    except (InvalidToken, ValueError) as exc:
        raise SecretError("Stored credentials cannot be decrypted. PUBLISHER_SECRET_KEY has changed; "
                          "reconnect the YouTube channel.") from exc


def check_password(settings, candidate: str) -> bool:
    expected = settings.publisher_admin_password
    return bool(expected) and hmac.compare_digest(candidate.encode(), expected.encode())


def _session_key(settings) -> bytes:
    # The password is part of the key, so changing it signs everyone out.
    return _derive(settings, b"publisher/session/" + settings.publisher_admin_password.encode())


def issue_session(settings, now: float | None = None) -> tuple[str, int]:
    """Return (token, expires_at_epoch). The token is `expiry.nonce.signature`."""
    expires = int((now if now is not None else time.time()) + settings.publisher_session_hours * 3600)
    payload = f"{expires}.{secrets.token_urlsafe(12)}"
    sig = hmac.new(_session_key(settings), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}", expires


def verify_session(settings, token: str, now: float | None = None) -> bool:
    if not settings.publisher_auth_configured or not token:
        return False
    payload, _, sig = token.rpartition(".")
    expected = hmac.new(_session_key(settings), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return False
    try:
        expires = int(payload.split(".", 1)[0])
    except ValueError:
        return False
    return expires > (now if now is not None else time.time())
