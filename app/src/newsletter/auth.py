"""Passwordless reader sessions.

No reader accounts are stored. A short-lived signed token is emailed, and a
longer-lived signed cookie identifies the reader afterwards. Both are HMAC
signed with SESSION_SECRET, so rotating that value signs everyone out.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

SESSION_COOKIE = "ai_brief_session"


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(kind: str, payload: str, secret: str) -> str:
    message = f"{kind}.{payload}".encode()
    digest = hmac.new(secret.encode(), message, hashlib.sha256).digest()
    return _b64encode(digest)


def _make(kind: str, email: str, secret: str, ttl_seconds: int) -> str:
    payload = _b64encode(
        json.dumps(
            {"e": email, "t": int(time.time())},
            separators=(",", ":"),
        ).encode()
    )
    return f"{payload}.{_sign(kind, payload, secret)}"


def _verify(
    kind: str, token: str, secret: str, ttl_seconds: int
) -> str | None:
    if not token or not secret:
        return None
    try:
        payload, signature = token.split(".", 1)
    except ValueError:
        return None
    if not hmac.compare_digest(signature, _sign(kind, payload, secret)):
        return None
    try:
        data = json.loads(_b64decode(payload))
        issued_at = int(data["t"])
        email = str(data["e"]).strip().lower()
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    age = time.time() - issued_at
    if age < -60 or age > ttl_seconds:
        return None
    if "@" not in email or len(email) > 254:
        return None
    return email


def create_login_token(email: str, secret: str, ttl_minutes: int = 15) -> str:
    return _make("login", email.strip().lower(), secret, ttl_minutes * 60)


def verify_login_token(
    token: str, secret: str, ttl_minutes: int = 15
) -> str | None:
    return _verify("login", token, secret, ttl_minutes * 60)


def create_session_token(email: str, secret: str, ttl_days: int = 30) -> str:
    return _make("session", email.strip().lower(), secret, ttl_days * 86400)


def verify_session_token(
    token: str, secret: str, ttl_days: int = 30
) -> str | None:
    return _verify("session", token, secret, ttl_days * 86400)
