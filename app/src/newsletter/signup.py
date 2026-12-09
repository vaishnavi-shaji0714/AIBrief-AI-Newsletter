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
from newsletter.listmonk_api import LookupUnavailable, find_subscriber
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

    item = _list_subscription(data, settings.listmonk_list_id)
    if not item:
        return
    if item.get("subscription_status") == "confirmed":
        return
    if item.get("optin") != "double":
        raise SignupUnavailable(
            "The newsletter list must use double opt-in confirmation."
        )
    list_uuid = str(item.get("uuid") or "")

    # Without the list UUID the listmonk opt-in page cannot confirm the right
    # subscription, so sending the link would only confuse the reader.
    if not list_uuid:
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


def _list_subscription(
    data: dict[str, Any], list_id: int | None
) -> dict[str, Any] | None:
    if not list_id:
        return None
    for item in data.get("lists") or []:
        if not isinstance(item, dict):
            continue
        try:
            matches = int(item.get("id")) == list_id
        except (TypeError, ValueError):
            continue
        if matches:
            return item
    return None


def _write_listmonk(
    settings: Settings,
    method: str,
    path: str,
    payload: dict[str, Any],
    email: str,
) -> None:
    try:
        with httpx.Client(timeout=20, auth=_auth(settings)) as client:
            response = getattr(client, method)(
                f"{_base(settings)}{path}", json=payload
            )
    except httpx.HTTPError as exc:
        log.warning("listmonk subscriber update failed: %s", redact(str(exc), email))
        raise SignupUnavailable("Subscription update failed. Try again.") from exc
    if response.status_code >= 400:
        log.warning(
            "listmonk subscriber update failed: %s", response.status_code
        )
        raise SignupUnavailable("Subscription update failed. Try again.")


def _prepare_resubscription(
    settings: Settings, email: str, data: dict[str, Any]
) -> dict[str, Any] | None:
    """Re-enable only an explicit resubscription, with a fresh double opt-in."""
    status = str(data.get("status") or "")
    if status == "blocklisted":
        return None
    if status not in {"enabled", "disabled"}:
        raise SignupUnavailable("This subscription cannot be changed online.")

    item = _list_subscription(data, settings.listmonk_list_id)
    subscription_status = (
        str(item.get("subscription_status") or "") if item else ""
    )
    needs_confirmation = status == "disabled" or subscription_status in {
        "",
        "unsubscribed",
    }
    if not needs_confirmation:
        return data
    if not item or item.get("optin") != "double":
        raise SignupUnavailable(
            "A fresh confirmation requires a double opt-in newsletter list."
        )

    try:
        subscriber_id = int(data["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SignupUnavailable("Subscription update failed. Try again.") from exc

    if subscription_status != "unconfirmed":
        _write_listmonk(
            settings,
            "put",
            "/api/subscribers/lists",
            {
                "ids": [subscriber_id],
                "action": "add",
                "target_list_ids": [settings.listmonk_list_id],
                "status": "unconfirmed",
            },
            email,
        )
    if status == "disabled":
        _write_listmonk(
            settings,
            "patch",
            f"/api/subscribers/{subscriber_id}",
            {"status": "enabled"},
            email,
        )

    refreshed = subscriber(email)
    refreshed_item = _list_subscription(refreshed or {}, settings.listmonk_list_id)
    if (
        not refreshed
        or refreshed.get("status") != "enabled"
        or not refreshed_item
        or refreshed_item.get("subscription_status") != "unconfirmed"
    ):
        raise SignupUnavailable("Subscription update failed. Try again.")
    return refreshed


def _send_listmonk_optin(
    settings: Settings,
    email: str,
    data: dict[str, Any],
    ip_hash: str | None,
    *,
    resend: bool,
) -> None:
    item = _list_subscription(data, settings.listmonk_list_id)
    if (
        not item
        or item.get("subscription_status") != "unconfirmed"
        or item.get("optin") != "double"
    ):
        return
    if resend and _confirmation_count(email) >= MAX_CONFIRMATIONS_PER_DAY:
        _audit(email, "signup", "confirmation_email_suppressed", ip_hash)
        return
    try:
        subscriber_id = int(data["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SignupUnavailable("Could not send the confirmation email.") from exc
    _write_listmonk(
        settings,
        "post",
        f"/api/subscribers/{subscriber_id}/optin",
        {},
        email,
    )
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
        data = subscriber(email) or {}
        if not data:
            raise SignupUnavailable("Subscription update failed. Try again.")
        data = _prepare_resubscription(settings, email, data) or {}
    elif 200 <= response.status_code < 300:
        outcome = "queued"
        try:
            data = response.json().get("data", {})
        except (TypeError, ValueError):
            data = {}
        membership = _list_subscription(data, settings.listmonk_list_id)
        if settings.send_optin_via_app and (
            not membership
            or not membership.get("uuid")
            or membership.get("subscription_status") is None
        ):
            data = subscriber(email) or {}
            if not data:
                raise SignupUnavailable("Subscriber confirmation is unavailable.")
    elif response.status_code in {400, 422}:
        log.warning(
            "listmonk rejected signup: %s", redact(response.text[:300], email)
        )
        raise SignupRejected("Enter a valid email address.")
    else:
        log.error("listmonk signup error %s", response.status_code)
        raise SignupUnavailable("Sign-up is temporarily unavailable.")

    if data:
        resend = response.status_code == 409
        if settings.send_optin_via_app:
            _send_app_optin(settings, email, data, ip_hash, resend=resend)
        elif resend:
            _send_listmonk_optin(
                settings, email, data, ip_hash, resend=True
            )

    _audit(email, "signup", outcome, ip_hash)
    return {
        "ok": True,
        "outcome": outcome,
        "message": (
            "If you can subscribe, check your inbox for a confirmation link. "
            "The link expires in 24 hours."
        ),
    }


def subscriber(email: str) -> dict[str, Any] | None:
    """Return the listmonk subscriber for an address, or None if absent.

    Uses listmonk's documented ``search`` parameter instead of a raw SQL
    ``query``, so the API user only needs ``subscribers:get`` and read access
    to the newsletter list. Search is not exact, so the shared lookup helper
    compares the returned address before accepting a row.
    """
    settings = get_settings()
    if not _configured(settings):
        raise SignupUnavailable("Subscriber tools are not configured.")
    email = email.strip().lower()
    if not valid_email(email):
        return None

    try:
        return find_subscriber(settings, email)
    except LookupUnavailable as exc:
        log.warning(
            "listmonk subscriber lookup failed: %s", redact(str(exc), email)
        )
        raise SignupUnavailable("Subscriber lookup failed.") from exc


def unsubscribe(email: str) -> bool:
    """Unsubscribe from the newsletter list without changing subscriber history."""
    settings = get_settings()
    record = subscriber(email)
    if not record:
        return False
    try:
        subscriber_id = int(record["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SignupUnavailable("Unsubscribe failed. Try again.") from exc
    _write_listmonk(
        settings,
        "put",
        "/api/subscribers/lists",
        {
            "ids": [subscriber_id],
            "action": "unsubscribe",
            "target_list_ids": [settings.listmonk_list_id],
        },
        email,
    )
    _audit(email, "unsubscribe", "list_unsubscribed")
    return True
