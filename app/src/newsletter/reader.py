"""Reader sign-in and subscription management.

Email magic links are the only login method. No password is stored. A
short-lived signed link is emailed, and a longer-lived signed cookie identifies
the reader afterwards. Rotating SESSION_SECRET signs everyone out.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from newsletter.auth import (
    SESSION_COOKIE,
    create_login_token,
    create_session_token,
    verify_login_token,
    verify_session_token,
)
from newsletter.config import get_settings
from newsletter.mailer import send_login_email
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


def _site_base(request: Request) -> str:
    settings = get_settings()
    host = request.headers.get("host", "")
    if host.startswith("localhost") or host.startswith("127.0.0.1"):
        return str(request.base_url).rstrip("/")
    return settings.site_url.rstrip("/")


def _session_email(request: Request) -> str | None:
    settings = get_settings()
    token = request.cookies.get(SESSION_COOKIE)
    if not token or not settings.session_secret:
        return None
    return verify_session_token(
        token, settings.session_secret, settings.session_ttl_days
    )


def _render_login(
    request: Request,
    *,
    sent: bool = False,
    error: str | None = None,
    email: str = "",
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
            "sent": sent,
            "error": error,
            "email": email,
            "login_ttl": settings.login_link_ttl_minutes,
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
        return _render_login(request, sent=True, email="")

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

    # Only send links to addresses that are actually on the list. The response
    # is identical either way, so this does not reveal who is subscribed.
    try:
        record = subscriber(email)
    except SignupUnavailable:
        log.exception("Could not check the subscriber list before sign-in")
        return _render_login(
            request,
            error="Sign-in is temporarily unavailable.",
            email=email,
            status_code=503,
        )
    if not record or str(record.get("status", "")) == "blocklisted":
        return _render_login(request, sent=True, email="")

    token = create_login_token(
        email, settings.session_secret, settings.login_link_ttl_minutes
    )
    link = f"{_site_base(request)}/login/verify?token={quote(token)}"
    try:
        send_login_email(settings, to_email=email, link=link)
    except Exception:
        log.exception("Could not send sign-in email")
        return _render_login(
            request,
            error="Could not send the sign-in email. Try again in a minute.",
            email=email,
            status_code=502,
        )

    return _render_login(request, sent=True, email="")


@router.get("/login/verify", response_model=None)
def login_verify(request: Request, token: str = "") -> RedirectResponse | HTMLResponse:
    settings = get_settings()
    email = verify_login_token(
        token, settings.session_secret, settings.login_link_ttl_minutes
    )
    if not email:
        return _render_login(
            request,
            error="This sign-in link is invalid or has expired. Request a new one.",
            status_code=400,
        )

    response = RedirectResponse("/account", status_code=303)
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
            if status == "enabled":
                subscriptions = record.get("lists") or []
                states = {
                    str(item.get("subscription_status", "")).lower()
                    for item in subscriptions
                    if isinstance(item, dict)
                }
                if "confirmed" in states:
                    status = "enabled"
                    status_label = "Confirmed"
                elif "unconfirmed" in states:
                    status = "pending"
                    status_label = "Pending confirmation"
                else:
                    status = "enabled"
                    status_label = "Subscribed"
            elif status == "disabled":
                status_label = "Unsubscribed"
            elif status == "blocklisted":
                status_label = "Blocked"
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
    except SignupUnavailable:
        log.exception("Unsubscribe failed")
        notice = "unsubscribe_failed"
    return RedirectResponse(f"/account?notice={notice}", status_code=303)


@router.post("/logout")
def logout(request: Request) -> RedirectResponse:
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
