"""Subscriber operations shared by the website, the sign-in flow, and MCP.

The listmonk admin API is the source of truth for subscribers. Nothing in this
module sends a campaign; it only manages list membership and status.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

import httpx

from newsletter.config import Settings, get_settings
from newsletter.db import connection
from newsletter.mailer import redact, send_optin_confirmation

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\Z")

# Cap how often a repeated sign-up can re-trigger the confirmation email, so
# the public form cannot be used to email-bomb an address. The cap only applies
# to resends for an existing subscriber; a brand-new signup always gets one.
MAX_CONFIRMATIONS_PER_DAY = 3


class SignupError(RuntimeError):
    pass


class SignupUnavailable(SignupError):
    pass


class SignupRejected(SignupError):
    pass


def valid_email(email: str) -> bool:
    return bool(EMAIL_RE.match(email)) and len(email) <= 254


def _auth(settings: Settings) -> tuple[str, str]:
    return (settings.listmonk_api_user, settings.listmonk_api_token)


def _base(settings: Settings) -> str:
    return settings.listmonk_url.rstrip("/")


def _configured(settings: Settings) -> bool:
    return bool(
        settings.listmonk_list_id
        and settings.listmonk_api_token
        and settings.listmonk_api_user
    )


def _audit(
    email: str, action: str, outcome: str, ip_hash: str | None = None
) -> None:
    """Best-effort audit row. Never turn bookkeeping into a user-facing error."""
    try:
        with connection("app") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO signup_events (email_hash, action, outcome, ip_hash)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        hashlib.sha256(email.encode()).hexdigest(),
                        action,
                        outcome,
                        ip_hash,
                    ),
                )
    except Exception:
        log.exception("Failed to record %s event", action)


def _confirmation_count(email: str) -> int:
    """How many confirmation emails were sent to this address in 24 hours."""
    try:
        with connection("app") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT count(*) AS n FROM signup_events
                    WHERE email_hash = %s
                      AND outcome = 'confirmation_email_sent'
                      AND created_at > now() - interval '24 hours'
                    """,
                    (hashlib.sha256(email.encode()).hexdigest(),),
                )
                row = cur.fetchone()
                return int(row["n"]) if row else 0
    except Exception:
        # Never block a fresh sign-up because bookkeeping is unavailable.
        log.exception("Confirmation rate check failed")
        return 0


def _send_app_optin(
    settings: Settings,
    email: str,
    data: dict[str, Any],
    ip_hash: str | None,
    *,
    resend: bool = False,
) -> None:
    """Send listmonk's confirm link from the app when listmonk SMTP is blocked."""
    subscriber_uuid = str(data.get("uuid") or "")
    if not subscriber_uuid:
        return
    if str(data.get("status") or "") not in {"", "enabled"}:
        return

    list_uuid = ""
    on_list = False
    for item in data.get("lists") or []:
        if not isinstance(item, dict):
            continue
        try:
            list_id = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        if list_id != settings.listmonk_list_id:
            continue
        on_list = True
        if item.get("subscription_status") == "confirmed":
            return
        list_uuid = str(item.get("uuid") or "")
        break

    # Without the list UUID the listmonk opt-in page cannot confirm the right
    # subscription, so sending the link would only confuse the reader.
    if not on_list or not list_uuid:
        return
    if resend and _confirmation_count(email) >= MAX_CONFIRMATIONS_PER_DAY:
        _audit(email, "signup", "confirmation_email_suppressed", ip_hash)
        return

    try:
        send_optin_confirmation(
            settings,
            to_email=email,
            subscriber_uuid=subscriber_uuid,
            list_uuid=list_uuid,
        )
    except Exception as exc:
        log.warning(
            "Opt-in confirmation email failed: %s", redact(str(exc), email)
        )
        _audit(email, "signup", "confirmation_email_failed", ip_hash)
        raise SignupUnavailable(
            "We could not send the confirmation email. Try again shortly."
        ) from exc
    _audit(email, "signup", "confirmation_email_sent", ip_hash)


def subscribe(
    email: str,
    name: str = "",
    *,
    ip_hash: str | None = None,
    source: str = "web",
) -> dict[str, Any]:
    """Create or update a subscriber with double opt-in left enabled."""
    settings = get_settings()
    email = email.strip().lower()
    name = (name or "").strip()[:120]
    if not valid_email(email):
        raise SignupRejected("Enter a valid email address.")
    if not _configured(settings):
        raise SignupUnavailable("Sign-up is not available yet.")

    payload = {
        "email": email,
        "name": name or "Subscriber",
        "status": "enabled",
        "lists": [settings.listmonk_list_id],
        "preconfirm_subscriptions": False,
        "attribs": {"source": source},
    }
    url = f"{_base(settings)}/api/subscribers"
    try:
        with httpx.Client(timeout=20, auth=_auth(settings)) as client:
            response = client.post(url, json=payload)
    except httpx.HTTPError as exc:
        log.warning("listmonk signup failed: %s", exc)
        raise SignupUnavailable("Sign-up is temporarily unavailable.") from exc

    data: dict[str, Any] = {}
    if response.status_code == 409:
        outcome = "already_exists"
        if settings.send_optin_via_app:
            try:
                existing = subscriber(email)
            except SignupUnavailable:
                existing = None
            if existing:
                data = existing
    elif 200 <= response.status_code < 300:
        outcome = "queued"
        try:
            data = response.json().get("data", {})
        except (TypeError, ValueError):
            data = {}
        # Some listmonk response shapes omit the list membership. Fetch it so
        # the confirmation link still carries the right list UUID.
        if settings.send_optin_via_app and not data.get("lists"):
            try:
                data = subscriber(email) or data
            except SignupUnavailable:
                pass
    elif response.status_code in {400, 422}:
        log.warning(
            "listmonk rejected signup: %s", redact(response.text[:300], email)
        )
        raise SignupRejected("Enter a valid email address.")
    else:
        log.error("listmonk signup error %s", response.status_code)
        raise SignupUnavailable("Sign-up is temporarily unavailable.")

    if settings.send_optin_via_app and data:
        _send_app_optin(
            settings,
            email,
            data,
            ip_hash,
            resend=response.status_code == 409,
        )

    _audit(email, "signup", outcome, ip_hash)
    return {
        "ok": True,
        "outcome": outcome,
        "message": "Check your inbox to confirm. The link expires in 24 hours.",
    }


def subscriber(email: str) -> dict[str, Any] | None:
    """Return the listmonk subscriber for an address, or None if absent."""
    settings = get_settings()
    if not _configured(settings):
        raise SignupUnavailable("Subscriber tools are not configured.")
    email = email.strip().lower()
    if not valid_email(email):
        return None

    url = f"{_base(settings)}/api/subscribers"
    params = {"query": f"subscribers.email = '{email}'", "per_page": 1}
    try:
        with httpx.Client(timeout=20, auth=_auth(settings)) as client:
            response = client.get(url, params=params)
    except httpx.HTTPError as exc:
        raise SignupUnavailable("Subscriber lookup failed.") from exc
    if response.status_code >= 400:
        log.warning("listmonk lookup failed: %s", response.status_code)
        raise SignupUnavailable("Subscriber lookup failed.")
    try:
        results = response.json()["data"]["results"]
    except (KeyError, TypeError, ValueError):
        raise SignupUnavailable("Subscriber lookup returned an unexpected response.")
    for row in results:
        if str(row.get("email", "")).lower() == email:
            return row
    return None


def unsubscribe(email: str) -> bool:
    """Disable a subscriber so no further campaigns are delivered."""
    settings = get_settings()
    record = subscriber(email)
    if not record:
        return False
    url = f"{_base(settings)}/api/subscribers/{record['id']}"
    try:
        with httpx.Client(timeout=20, auth=_auth(settings)) as client:
            response = client.patch(url, json={"status": "disabled"})
    except httpx.HTTPError as exc:
        raise SignupUnavailable("Unsubscribe failed. Try again.") from exc
    if response.status_code >= 400:
        log.warning("listmonk unsubscribe failed: %s", response.status_code)
        raise SignupUnavailable("Unsubscribe failed. Try again.")
    _audit(email, "unsubscribe", "disabled")
    return True
