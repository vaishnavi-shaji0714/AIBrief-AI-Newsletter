"""Passwordless reader sessions.

No reader accounts are stored. A short-lived six-digit code is emailed, and a
longer-lived signed cookie identifies the reader afterwards. Both the code
token and the session cookie are HMAC signed with SESSION_SECRET, so rotating
that value invalidates every outstanding code and signs everyone out.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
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


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def create_login_code(
    email: str, secret: str, ttl_minutes: int = 10
) -> tuple[str, str]:
    """Return a six-digit code and the signed token that proves it was issued.

    Only the hash of the code is stored in the token. The token is shown to the
    browser that requested it, so leaking it does not reveal the code.
    """
    code = f"{secrets.randbelow(1_000_000):06d}"
    payload = _b64encode(
        json.dumps(
            {
                "e": email.strip().lower(),
                "c": _code_hash(code),
                "t": int(time.time()),
            },
            separators=(",", ":"),
        ).encode()
    )
    token = f"{payload}.{_sign('code', payload, secret)}"
    return code, token


def verify_login_code(
    token: str, code: str, secret: str, ttl_minutes: int = 10
) -> str | None:
    if not token or not secret or not code:
        return None
    code = code.strip()
    if len(code) != 6 or not code.isdigit():
        return None
    try:
        payload, signature = token.split(".", 1)
    except ValueError:
        return None
    if not hmac.compare_digest(signature, _sign("code", payload, secret)):
        return None
    try:
        data = json.loads(_b64decode(payload))
        issued_at = int(data["t"])
        email = str(data["e"]).strip().lower()
        expected = str(data["c"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    age = time.time() - issued_at
    if age < -60 or age > ttl_minutes * 60:
        return None
    if "@" not in email or len(email) > 254:
        return None
    if not hmac.compare_digest(expected, _code_hash(code)):
        return None
    return email


def create_session_token(email: str, secret: str, ttl_days: int = 30) -> str:
    return _make("session", email.strip().lower(), secret, ttl_days * 86400)


def verify_session_token(
    token: str, secret: str, ttl_days: int = 30
) -> str | None:
    return _verify("session", token, secret, ttl_days * 86400)
