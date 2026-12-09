"""Reader sign-in and subscription management.

Email is the only credential. A reader enters their address, receives a
six-digit code, and enters that code to open their account. No password is
stored. A longer-lived signed cookie identifies the reader afterwards.
Rotating SESSION_SECRET invalidates every outstanding code and session.
"""

from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from newsletter.auth import (
    SESSION_COOKIE,
    create_login_code,
    create_session_token,
    verify_login_code,
    verify_session_token,
)
from newsletter.config import get_settings
from newsletter.mailer import redact, send_login_code
from newsletter.public_site import _base_context
from newsletter.signup import (
    SignupUnavailable,
    subscriber,
    unsubscribe,
    valid_email,
)

log = logging.getLogger(__name__)
router = APIRouter()
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

_login_hits: dict[str, list[float]] = {}


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        # Caddy appends the real peer address; the leftmost value is spoofable.
        parts = [part.strip() for part in forwarded.split(",") if part.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"


def _rate_limited(key: str, *, limit: int = 5, window: int = 3600) -> bool:
    now = time.time()
    hits = [hit for hit in _login_hits.get(key, []) if now - hit < window]
    if len(hits) >= limit:
        _login_hits[key] = hits
        return True
    hits.append(now)
    _login_hits[key] = hits
    return False


def _same_origin(request: Request) -> bool:
    settings = get_settings()
    origin = request.headers.get("origin")
    if not origin:
        return True
    allowed = {settings.site_url.rstrip("/"), str(request.base_url).rstrip("/")}
    return origin.rstrip("/") in allowed


def _session_email(request: Request) -> str | None:
    settings = get_settings()
    token = request.cookies.get(SESSION_COOKIE)
    if not token or not settings.session_secret:
        return None
    return verify_session_token(
        token, settings.session_secret, settings.session_ttl_days
    )


def _set_session(response: HTMLResponse | RedirectResponse, email: str, request: Request) -> None:
    settings = get_settings()
    secure = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        == "https"
    )
    response.set_cookie(
        SESSION_COOKIE,
        create_session_token(
            email, settings.session_secret, settings.session_ttl_days
        ),
        max_age=settings.session_ttl_days * 86400,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )


def _render_login(
    request: Request,
    *,
    step: str = "email",
    sent: bool = False,
    error: str | None = None,
    email: str = "",
    pending_token: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    settings = get_settings()
    context = _base_context(
        request,
        title=f"Sign in · {settings.newsletter_name}",
        description="Sign in by email to manage your subscription.",
        canonical=settings.site_url.rstrip("/") + "/login",
    )
    context.update(
        {
            "step": step,
            "sent": sent,
            "error": error,
            "email": email,
            "pending_token": pending_token,
            "code_ttl": settings.login_code_ttl_minutes,
        }
    )
    return TEMPLATES.TemplateResponse(
        request, "public/login.html", context, status_code=status_code
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    if _session_email(request):
        return RedirectResponse("/account", status_code=303)
    return _render_login(request)


@router.post("/login")
async def login_submit(request: Request) -> HTMLResponse:
    settings = get_settings()
    if not _same_origin(request):
        return _render_login(request, error="Cross-origin request blocked.", status_code=403)

    form = await request.form()
    email = str(form.get("email", "")).strip().lower()[:254]
    company = str(form.get("company", "")).strip()
    if company:
        return _render_login(
            request,
            step="code",
            sent=True,
            email=email,
            pending_token="",
        )

    ip = _client_ip(request)
    if _rate_limited(f"ip:{ip}", limit=10) or (
        email and _rate_limited(f"email:{email}", limit=5)
    ):
        return _render_login(
            request,
            error="Too many attempts. Try again later.",
            email=email,
            status_code=429,
        )

    if not valid_email(email):
        return _render_login(
            request,
            error="Enter a valid email address.",
            email=email,
            status_code=400,
        )
    if not settings.session_secret:
        return _render_login(
            request,
            error="Sign-in is not configured on this server.",
            email=email,
            status_code=503,
        )
    if not settings.smtp_host:
        return _render_login(
            request,
            error="Sign-in email is not configured on this server.",
            email=email,
            status_code=503,
        )

    # Only send codes to addresses that are actually on the list. The response
    # is identical either way, so this does not reveal who is subscribed.
    try:
        record = subscriber(email)
    except SignupUnavailable as exc:
        log.warning(
            "Could not check the subscriber list before sign-in: %s",
            redact(str(exc), email),
        )
        return _render_login(
            request,
            error="Sign-in is temporarily unavailable.",
            email=email,
            status_code=503,
        )

    code, token = create_login_code(
        email, settings.session_secret, settings.login_code_ttl_minutes
    )
    if not record or str(record.get("status", "")) == "blocklisted":
        return _render_login(
            request,
            step="code",
            sent=True,
            email=email,
            pending_token=token,
        )

    try:
        send_login_code(settings, to_email=email, code=code)
    except Exception as exc:
        log.warning("Could not send sign-in code: %s", redact(str(exc), email))
        return _render_login(
            request,
            error="Could not send the sign-in code. Try again in a minute.",
            email=email,
            status_code=502,
        )

    return _render_login(
        request,
        step="code",
        sent=True,
        email=email,
        pending_token=token,
    )


@router.post("/login/code")
async def login_code_submit(request: Request) -> HTMLResponse:
    settings = get_settings()
    if not _same_origin(request):
        return _render_login(
            request, step="code", error="Cross-origin request blocked.", status_code=403
        )

    form = await request.form()
    email = str(form.get("email", "")).strip().lower()[:254]
    token = str(form.get("token", ""))[:512]
    code = str(form.get("code", "")).strip()[:12]
    company = str(form.get("company", "")).strip()
    if company:
        return _render_login(
            request, step="code", error="That code is not valid.", email=email,
            pending_token=token, status_code=400,
        )

    ip = _client_ip(request)
    token_key = hashlib.sha256(token.encode()).hexdigest()[:24]
    if _rate_limited(f"code-ip:{ip}", limit=20, window=900) or _rate_limited(
        f"code-token:{token_key}", limit=5, window=900
    ):
        return _render_login(
            request,
            step="code",
            error="Too many attempts. Request a new code.",
            email=email,
            status_code=429,
        )

    verified = verify_login_code(
        token, code, settings.session_secret, settings.login_code_ttl_minutes
    )
    if not verified:
        return _render_login(
            request,
            step="code",
            error="That code is wrong or has expired. Try again.",
            email=email,
            pending_token=token,
            status_code=400,
        )

    response = RedirectResponse("/account", status_code=303)
    _set_session(response, verified, request)
    return response


@router.get("/account", response_class=HTMLResponse)
def account_page(request: Request) -> HTMLResponse:
    email = _session_email(request)
    if not email:
        return RedirectResponse("/login", status_code=303)

    settings = get_settings()
    notice = request.query_params.get("notice", "")
    message = {
        "unsubscribed": "You are unsubscribed. No further issues will be sent.",
        "unsubscribed_missing": "That address is not on the subscriber list.",
        "unsubscribe_failed": "Unsubscribe failed. Try again, or email the owner.",
    }.get(notice)
    error = None
    status = "unknown"
    status_label = "Not on the subscriber list"
    try:
        record = subscriber(email)
        if record:
            status = str(record.get("status", "unknown"))
            target = next(
                (
                    item
                    for item in record.get("lists") or []
                    if isinstance(item, dict)
                    and str(item.get("id")) == str(settings.listmonk_list_id)
                ),
                None,
            )
            subscription_status = (
                str(target.get("subscription_status", "")).lower()
                if target
                else ""
            )
            if status == "blocklisted":
                status_label = "Blocked"
            elif status == "disabled" or subscription_status == "unsubscribed":
                status = "unsubscribed"
                status_label = "Unsubscribed"
            elif status == "enabled" and subscription_status == "confirmed":
                status = "enabled"
                status_label = "Confirmed"
            elif status == "enabled" and subscription_status == "unconfirmed":
                status = "pending"
                status_label = "Pending confirmation"
            elif status == "enabled":
                status_label = "Subscribed"
            else:
                status_label = status.replace("_", " ").capitalize()
        else:
            status = "unknown"
            status_label = "Not on the subscriber list"
    except SignupUnavailable:
        status = "unavailable"
        status_label = "Unavailable on this server"
        error = "Subscription tools are not configured on this server."

    context = _base_context(
        request,
        title=f"Your account · {settings.newsletter_name}",
        description="Your subscription status and sign-out.",
        canonical=settings.site_url.rstrip("/") + "/account",
    )
    context.update(
        {
            "email": email,
            "status": status,
            "status_label": status_label,
            "message": message,
            "error": error,
        }
    )
    return TEMPLATES.TemplateResponse(request, "public/account.html", context)


@router.post("/account/unsubscribe")
async def account_unsubscribe(request: Request) -> RedirectResponse:
    if not _same_origin(request):
        return RedirectResponse("/account", status_code=303)
    email = _session_email(request)
    if not email:
        return RedirectResponse("/login", status_code=303)
    try:
        removed = unsubscribe(email)
        notice = "unsubscribed" if removed else "unsubscribed_missing"
    except SignupUnavailable as exc:
        log.warning("Unsubscribe failed: %s", redact(str(exc), email))
        notice = "unsubscribe_failed"
    return RedirectResponse(f"/account?notice={notice}", status_code=303)


@router.post("/logout")
def logout(request: Request) -> RedirectResponse:
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
