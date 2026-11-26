"""Password hashing and the signed session cookie. No extra dependencies."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

from shared.db import DATA_DIR

SESSION_COOKIE = "leads_session"
SESSION_DAYS = 7
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def _secret() -> bytes:
    path = DATA_DIR / ".session-secret"
    if not path.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(secrets.token_bytes(32))
    return path.read_bytes()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), **_SCRYPT)
    return hmac.compare_digest(digest.hex(), digest_hex)


def make_cookie(user_id: int) -> str:
    expires = int(time.time()) + SESSION_DAYS * 86400
    payload = f"{user_id}.{expires}"
    signature = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{signature}"


def read_cookie(value: str | None) -> int | None:
    """The user id in a valid cookie, or None."""
    if not value:
        return None
    try:
        raw_id, raw_exp, signature = value.split(".")
        payload = f"{raw_id}.{raw_exp}"
    except ValueError:
        return None
    expected = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, signature):
        return None
    if int(raw_exp) < time.time():
        return None
    return int(raw_id)


def random_password(length: int = 12) -> str:
    return secrets.token_urlsafe(length)


def enter_token() -> str:
    """A one-day link token, printed by `python -m app.main login-link`."""
    day = time.strftime("%Y-%m-%d")
    return hmac.new(_secret(), f"enter:{day}".encode(), hashlib.sha256).hexdigest()[:32]


def enter_valid(value: str) -> bool:
    return hmac.compare_digest(enter_token(), value)


def cookie_settings() -> dict:
    return {"httponly": True, "samesite": "lax", "max_age": SESSION_DAYS * 86400, "path": "/"}
