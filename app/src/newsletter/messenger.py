"""listmonk custom messenger backed by this app's existing SMTP path.

listmonk v6.2.0 POSTs one recipient per request to the configured messenger.
The endpoint authenticates listmonk with HTTP Basic, validates the payload,
checks that the recipient is still a confirmed subscriber on the newsletter
list, and only then hands the message to ``mailer._smtp_send``. SMTP runs on
Vercel because Render's free tier blocks outbound SMTP ports.

Security properties:

* HTTP Basic auth with constant-time comparisons; no unauthenticated relay.
* The sender is always ``FROM_NAME`` / ``FROM_EMAIL``. A payload that tries to
  override the sender is rejected.
* Only enabled, non-blocklisted subscribers confirmed on ``LISTMONK_LIST_ID``
  are accepted, checked against listmonk on every request.
* Duplicate deliveries are suppressed with a persistent
  ``messenger_sends`` row keyed by campaign UUID + subscriber UUID.
* Emails are never written to logs or stored error text.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from newsletter.config import Settings, get_settings
from newsletter.db import connection
from newsletter.listmonk_api import LookupUnavailable, find_subscriber
from newsletter.mailer import _smtp_send, redact
from newsletter.signup import valid_email

log = logging.getLogger(__name__)

router = APIRouter()

MAX_BODY_BYTES = 1_000_000
MAX_RECIPIENTS = 50
MAX_ATTEMPTS = 5
# A claim older than this is considered abandoned (the process crashed after
# claiming but before recording a result). It can then be retried once.
STALE_CLAIM_MINUTES = 15

_UNRENDERED_UNSUBSCRIBE = re.compile(
    r"\{\{\s*\$?UnsubscribeURL(?:\s+\.)?\s*\}\}", re.IGNORECASE
)

# listmonk v6.2.0 sends the campaign's stored content type unchanged. The
# built-in email messenger treats every type except "plain" as HTML, and
# listmonk has already rendered markdown/richtext/visual to HTML before the
# postback, so the app accepts all of them and only "plain" is sent as text.
LISTMONK_CONTENT_TYPES = {"html", "plain", "richtext", "markdown", "visual"}


class MessengerError(RuntimeError):
    status_code = 400
    public_message = "Messenger request rejected"

    def __init__(self, message: str = "") -> None:
        super().__init__(message or self.public_message)


class MessengerAuthError(MessengerError):
    status_code = 401
    public_message = "Authentication required"


class MessengerRejected(MessengerError):
    status_code = 403
    public_message = "Recipient rejected"


class MessengerBusy(MessengerError):
    status_code = 409
    public_message = "A send is already in progress"


class MessengerRateLimited(MessengerError):
    status_code = 429
    public_message = "Delivery limit reached"


class MessengerUnavailable(MessengerError):
    status_code = 503
    public_message = "Messenger is temporarily unavailable"


class MessengerDeliveryError(MessengerError):
    status_code = 502
    public_message = "SMTP delivery failed"


class MessengerSkipped(MessengerError):
    public_message = "Recipient is no longer eligible"


def _sanitized_validation_fields(exc: ValidationError) -> list[str]:
    """Field paths and error types only; never values, bodies, or inputs."""
    fields: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ())) or "_root"
        kind = str(error.get("type", "unknown"))
        fields.append(f"{location}:{kind}"[:160])
    return fields


def _require_auth(request: Request, settings: Settings) -> None:
    if not settings.messenger_username or not settings.messenger_password:
        raise MessengerUnavailable("Messenger credentials are not configured")

    header = request.headers.get("authorization", "")
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic" or not encoded:
        raise MessengerAuthError()

    try:
        decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise MessengerAuthError() from exc

    username, separator, password = decoded.partition(":")
    if not separator:
        raise MessengerAuthError()

    user_ok = secrets.compare_digest(
        username.encode("utf-8"), settings.messenger_username.encode("utf-8")
    )
    pass_ok = secrets.compare_digest(
        password.encode("utf-8"), settings.messenger_password.encode("utf-8")
    )
    if not (user_ok and pass_ok):
        raise MessengerAuthError()


class Recipient(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    uuid: UUID
    email: str = Field(min_length=3, max_length=254)
    name: str = ""
    # listmonk serializes an empty attribute map as JSON null.
    attribs: dict[str, Any] | None = None
    status: Literal["enabled", "disabled", "blocklisted"] = "enabled"

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not valid_email(value):
            raise ValueError("invalid recipient email")
        return value

class Campaign(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    uuid: UUID
    name: str = Field(min_length=1, max_length=255)
    # listmonk serializes an untagged campaign's tags as JSON null.
    tags: list[str] | None = Field(default=None, max_length=50)
    headers: list[dict[str, str]] | None = None
    from_email: str = ""


class MessengerPayload(BaseModel):
    # Body whitespace is preserved exactly: listmonk already rendered it.
    model_config = ConfigDict(extra="ignore")

    subject: str = Field(min_length=1, max_length=998)
    body: str = Field(min_length=1)
    content_type: str
    recipients: list[Recipient] = Field(min_length=1, max_length=MAX_RECIPIENTS)
    campaign: Campaign
    from_email: str = ""
    # listmonk serializes no attachments as JSON null.
    attachments: list[Any] | None = None

    @field_validator("subject")
    @classmethod
    def _single_line_subject(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("subject must not be empty")
        if "\r" in value or "\n" in value:
            raise ValueError("subject must be a single line")
        return value

    @field_validator("body")
    @classmethod
    def _bounded_body(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_BODY_BYTES:
            raise ValueError("body is too large")
        return value

    @field_validator("content_type")
    @classmethod
    def _supported_content(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in LISTMONK_CONTENT_TYPES:
            raise ValueError("content_type is not supported")
        return value

    @field_validator("attachments")
    @classmethod
    def _no_attachments(cls, value: list[Any] | None) -> list[Any] | None:
        if value:
            raise ValueError("attachments are not supported")
        return value


@dataclass(frozen=True)
class Claim:
    should_send: bool
    duplicate: bool = False
    skipped: bool = False
    reason: str = ""


def claim_send(
    settings: Settings,
    campaign_uuid: str,
    subscriber_uuid: str,
    email: str,
) -> Claim:
    """Reserve one campaign+subscriber pair, or report why it is skipped."""
    email_hash = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()
    try:
        with connection("app") as conn:
            with conn.cursor() as cur:
                if settings.messenger_daily_limit > 0:
                    cur.execute(
                        """
                        SELECT count(*) AS n FROM messenger_sends
                        WHERE status = 'sent'
                          AND updated_at > now() - interval '24 hours'
                        """
                    )
                    row = cur.fetchone()
                    if row and int(row["n"]) >= settings.messenger_daily_limit:
                        raise MessengerRateLimited()

                cur.execute(
                    """
                    INSERT INTO messenger_sends
                        (campaign_uuid, subscriber_uuid, email_hash, status, attempts)
                    VALUES (%s, %s, %s, 'sending', 1)
                    ON CONFLICT (campaign_uuid, subscriber_uuid) DO NOTHING
                    RETURNING id
                    """,
                    (campaign_uuid, subscriber_uuid, email_hash),
                )
                if cur.fetchone():
                    return Claim(True)

                cur.execute(
                    """
                    SELECT status, attempts,
                           updated_at < now() - make_interval(mins => %s) AS stale
                    FROM messenger_sends
                    WHERE campaign_uuid = %s AND subscriber_uuid = %s
                    FOR UPDATE
                    """,
                    (STALE_CLAIM_MINUTES, campaign_uuid, subscriber_uuid),
                )
                existing = cur.fetchone()
                if not existing:
                    return Claim(True)
                if existing["status"] == "sent":
                    return Claim(False, duplicate=True)
                if existing["status"] == "skipped":
                    return Claim(
                        False,
                        skipped=True,
                        reason=existing.get("error") or "",
                    )
                if existing["status"] == "sending" and not existing["stale"]:
                    return Claim(False, reason="a send is already in progress")
                if int(existing["attempts"]) >= MAX_ATTEMPTS:
                    return Claim(False, reason="too many failed attempts")

                cur.execute(
                    """
                    UPDATE messenger_sends
                    SET status = 'sending', attempts = attempts + 1,
                        updated_at = now(), error = NULL
                    WHERE campaign_uuid = %s AND subscriber_uuid = %s
                    """,
                    (campaign_uuid, subscriber_uuid),
                )
                return Claim(True)
    except MessengerError:
        raise
    except Exception as exc:
        log.exception("Messenger send-state lookup failed")
        raise MessengerUnavailable("Send state is unavailable") from exc


def mark_sent(
    campaign_uuid: str, subscriber_uuid: str, message_id: str
) -> None:
    try:
        with connection("app") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE messenger_sends
                    SET status = 'sent', message_id = %s, error = NULL,
                        updated_at = now()
                    WHERE campaign_uuid = %s AND subscriber_uuid = %s
                    """,
                    (message_id, campaign_uuid, subscriber_uuid),
                )
    except Exception:
        # The SMTP server already accepted the message. Losing the bookkeeping
        # row only risks a duplicate on a later stale retry, which is why the
        # limitation is documented; it must not turn into a failed response.
        log.exception("Failed to record messenger success")


def mark_failed(campaign_uuid: str, subscriber_uuid: str, error: str) -> None:
    try:
        with connection("app") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE messenger_sends
                    SET status = 'failed', error = %s, updated_at = now()
                    WHERE campaign_uuid = %s AND subscriber_uuid = %s
                    """,
                    (redact(error)[:500], campaign_uuid, subscriber_uuid),
                )
    except Exception:
        log.exception("Failed to record messenger failure")


def mark_skipped(
    campaign_uuid: str, subscriber_uuid: str, reason: str
) -> None:
    try:
        with connection("app") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE messenger_sends
                    SET status = 'skipped', error = %s, updated_at = now()
                    WHERE campaign_uuid = %s AND subscriber_uuid = %s
                    """,
                    (reason[:200], campaign_uuid, subscriber_uuid),
                )
    except Exception:
        log.exception("Failed to record messenger skip")


def _verify_recipient(settings: Settings, recipient: Recipient) -> None:
    """Fail closed unless listmonk says this address is confirmed and enabled.

    The lookup uses the documented ``search`` parameter (exact matched in
    Python), not a raw SQL ``query``, so it works with an API user that only has
    ``subscribers:get`` and read access to the newsletter list. The direct
    subscriber endpoint re-reads the record so eligibility is current at the
    moment of delivery.
    """
    if not (
        settings.listmonk_api_user
        and settings.listmonk_api_token
        and settings.listmonk_list_id
    ):
        raise MessengerUnavailable("Recipient verification is not configured")

    try:
        row = find_subscriber(settings, recipient.email, fresh=True)
    except LookupUnavailable as exc:
        log.warning(
            "listmonk recipient lookup failed: %s",
            redact(str(exc), recipient.email),
        )
        raise MessengerUnavailable("Recipient verification failed") from exc

    if not row:
        raise MessengerSkipped("recipient is not subscribed")
    wanted_uuid = str(recipient.uuid).lower()
    if str(row.get("uuid", "")).strip().lower() != wanted_uuid:
        raise MessengerRejected("recipient does not match the subscriber")
    if str(row.get("email", "")).strip().lower() != recipient.email:
        raise MessengerRejected("recipient does not match the subscriber")
    if str(row.get("status", "")) != "enabled":
        raise MessengerSkipped("subscriber is not enabled")

    membership_status = ""
    for item in row.get("lists") or []:
        if not isinstance(item, dict):
            continue
        try:
            list_id = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        if list_id == settings.listmonk_list_id:
            membership_status = str(item.get("subscription_status") or "")
            break
    if membership_status != "confirmed":
        raise MessengerSkipped("recipient is not confirmed on the newsletter list")


def _sender_allowed(settings: Settings, payload: MessengerPayload) -> bool:
    expected = settings.from_email.strip().lower()
    if not expected:
        return False
    for value in (payload.from_email, payload.campaign.from_email):
        if value and parseaddr(value)[1].strip().lower() != expected:
            return False
    return True


def _build_message(
    settings: Settings, payload: MessengerPayload, recipient: Recipient
) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = payload.subject
    message["From"] = formataddr((settings.from_name, settings.from_email))
    message["To"] = recipient.email
    message["Message-ID"] = make_msgid(
        domain=settings.from_email.split("@")[-1] or "aibrief.dev"
    )
    if payload.content_type == "plain":
        message.set_content(payload.body)
    else:
        message.set_content(payload.body, subtype="html")
    return message


def _deliver(
    settings: Settings,
    payload: MessengerPayload,
    recipient: Recipient,
    correlation_id: str = "",
) -> str:
    claim = claim_send(
        settings,
        str(payload.campaign.uuid),
        str(recipient.uuid),
        recipient.email,
    )
    if not claim.should_send:
        if claim.duplicate:
            return "duplicate"
        if claim.skipped:
            return "skipped"
        raise MessengerBusy(claim.reason)

    try:
        if recipient.status != "enabled":
            raise MessengerSkipped("subscriber is not enabled")
        _verify_recipient(settings, recipient)
        message = _build_message(settings, payload, recipient)
        _smtp_send(settings, message, timeout=15)
    except MessengerSkipped as exc:
        mark_skipped(
            str(payload.campaign.uuid),
            str(recipient.uuid),
            str(exc),
        )
        log.info(
            "Messenger skipped correlation_id=%s campaign=%s subscriber=%s",
            correlation_id,
            payload.campaign.uuid,
            recipient.uuid,
        )
        return "skipped"
    except MessengerError:
        mark_failed(
            str(payload.campaign.uuid),
            str(recipient.uuid),
            "recipient rejected",
        )
        raise
    except Exception as exc:
        safe_error = redact(str(exc), recipient.email)
        mark_failed(str(payload.campaign.uuid), str(recipient.uuid), safe_error)
        log.warning(
            "SMTP delivery failed correlation_id=%s campaign=%s subscriber=%s error=%s",
            correlation_id,
            payload.campaign.uuid,
            recipient.uuid,
            safe_error,
        )
        raise MessengerDeliveryError() from exc

    mark_sent(
        str(payload.campaign.uuid),
        str(recipient.uuid),
        str(message["Message-ID"]),
    )
    log.info(
        "Messenger delivered correlation_id=%s campaign=%s subscriber=%s content=%s",
        correlation_id,
        payload.campaign.uuid,
        recipient.uuid,
        payload.content_type,
    )
    return "sent"


@router.post("/api/messenger")
async def messenger(request: Request) -> JSONResponse:
    settings = get_settings()
    correlation_id = uuid4().hex[:16]

    try:
        _require_auth(request, settings)
    except MessengerAuthError:
        return JSONResponse(
            {"ok": False, "error": "authentication required"},
            status_code=401,
            headers={"WWW-Authenticate": "Basic"},
        )
    except MessengerUnavailable as exc:
        return JSONResponse(
            {"ok": False, "error": exc.public_message},
            status_code=exc.status_code,
        )

    if not settings.from_email:
        return JSONResponse(
            {"ok": False, "error": "FROM_EMAIL is not configured"},
            status_code=503,
        )

    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES + 100_000:
        return JSONResponse(
            {"ok": False, "error": "payload is too large"}, status_code=413
        )

    try:
        payload = MessengerPayload.model_validate_json(raw)
    except ValidationError as exc:
        # Log only rejected field paths and error types. Never log the body,
        # recipient addresses, attributes, headers, or the raw request.
        log.warning(
            "Messenger payload rejected correlation_id=%s fields=%s",
            correlation_id,
            ",".join(_sanitized_validation_fields(exc))[:1000],
        )
        return JSONResponse(
            {
                "ok": False,
                "error": "invalid messenger payload",
                "correlation_id": correlation_id,
            },
            status_code=422,
        )

    if not _sender_allowed(settings, payload):
        log.warning(
            "Messenger rejected a sender override correlation_id=%s campaign=%s",
            correlation_id,
            payload.campaign.uuid,
        )
        return JSONResponse(
            {
                "ok": False,
                "error": "sender address is not allowed",
                "correlation_id": correlation_id,
            },
            status_code=422,
        )

    # listmonk renders the body per subscriber before calling the messenger, so
    # this placeholder must already be gone. Sending it anyway would give the
    # reader a broken unsubscribe link; fail closed instead.
    if _UNRENDERED_UNSUBSCRIBE.search(payload.body):
        log.warning(
            "Messenger rejected an unrendered body correlation_id=%s campaign=%s",
            correlation_id,
            payload.campaign.uuid,
        )
        return JSONResponse(
            {
                "ok": False,
                "error": "body was not rendered per recipient",
                "correlation_id": correlation_id,
            },
            status_code=422,
        )

    sent = 0
    duplicates = 0
    skipped = 0
    failures = 0
    first_error: MessengerError | None = None

    for recipient in payload.recipients:
        try:
            outcome = _deliver(settings, payload, recipient, correlation_id)
        except MessengerError as exc:
            failures += 1
            if first_error is None:
                first_error = exc
            log.warning(
                "Messenger skipped correlation_id=%s campaign=%s subscriber=%s reason=%s",
                correlation_id,
                payload.campaign.uuid,
                recipient.uuid,
                exc.public_message,
            )
            continue
        if outcome == "duplicate":
            duplicates += 1
        elif outcome == "skipped":
            skipped += 1
        else:
            sent += 1

    if failures:
        status_code = (
            first_error.status_code
            if sent == 0 and duplicates == 0 and first_error is not None
            else 502
        )
        return JSONResponse(
            {
                "ok": False,
                "sent": sent,
                "duplicates": duplicates,
                "skipped": skipped,
                "failed": failures,
                "error": (
                    first_error.public_message
                    if first_error is not None
                    else "delivery failed"
                ),
                "correlation_id": correlation_id,
            },
            status_code=status_code,
        )

    log.info(
        "Messenger batch accepted correlation_id=%s campaign=%s sent=%s duplicates=%s",
        correlation_id,
        payload.campaign.uuid,
        sent,
        duplicates,
    )
    return JSONResponse(
        {
            "ok": True,
            "sent": sent,
            "duplicates": duplicates,
            "skipped": skipped,
            "correlation_id": correlation_id,
        },
        status_code=200,
    )
