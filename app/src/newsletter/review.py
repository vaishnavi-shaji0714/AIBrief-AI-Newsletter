from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hashlib
import logging
import secrets
import time
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from psycopg.types.json import Jsonb

from newsletter.checks.schema_check import schema_errors, validate_issue
from newsletter.checks.style_check import check_style, format_violations
from newsletter.config import get_settings
from newsletter.db import close_pools, connection, init_pool
from newsletter.mailer import render_email_document, render_issue_fragment
from newsletter.messenger import router as messenger_router
from newsletter.public_site import router as public_router
from newsletter.reader import router as reader_router
from newsletter.scheduler import shutdown_scheduler, start_scheduler
from newsletter.sharing import public_issue_share_url
from newsletter.sending import (
    ApprovalError,
    approve_issue,
    discard_issue,
    issue_from_row,
    load_issue,
    load_opened_pages,
    refresh_delivery_status,
    send_issue,
    send_test,
    withdraw_issue,
)
from newsletter.signup import (
    SignupRejected,
    SignupUnavailable,
    subscribe as subscribe_email,
)

log = logging.getLogger(__name__)
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

try:  # MCP is optional for local tests; it is installed in the container.
    from newsletter.mcp_server import http_app as mcp_http_app
    from newsletter.mcp_server import mcp as private_mcp_server
    from newsletter.mcp_server import public_mcp as public_mcp_server
    from newsletter.mcp_server import public_http_app as public_mcp_http_app

    MCP_ENABLED = True
except Exception as exc:  # pragma: no cover - depends on the local environment
    mcp_http_app = None
    private_mcp_server = None
    public_mcp_server = None
    public_mcp_http_app = None
    MCP_ENABLED = False
    log.warning("MCP server unavailable: %s", exc)

security = HTTPBasic(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    init_pool("app", settings.database_url)
    init_pool("agent", settings.agent_database_url)
    if settings.site_url.startswith("https://"):
        if not settings.mcp_token:
            log.warning(
                "MCP_TOKEN is empty; /mcp is disabled (503) for HTTPS deployments"
            )
        if not settings.session_secret:
            log.warning("SESSION_SECRET is empty; reader sign-in is disabled")
    if settings.enable_scheduler:
        start_scheduler()
    stack = AsyncExitStack()
    for server in (private_mcp_server, public_mcp_server):
        if server is None:
            continue
        try:
            await stack.enter_async_context(server.session_manager.run())
        except RuntimeError:
            log.warning("MCP session manager was already started; skipping")
    log.info("Review app started")
    try:
        yield
    finally:
        await stack.aclose()
        shutdown_scheduler()
        close_pools()


app = FastAPI(
    title="AI Brief review",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def protect_personalised_html(request: Request, call_next):
    """Keep a signed-in render from being cached and served to another reader.

    Public HTML varies only by the session cookie (the header shows ``Account``
    or ``Sign in``), but a shared cache cannot see that without a hint. Feeds,
    JSON and static files are identical for everyone and stay cacheable.
    """
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("text/html"):
        response.headers.setdefault("Cache-Control", "private, no-cache")
        existing = response.headers.get("vary")
        if existing:
            if "cookie" not in existing.lower():
                response.headers["Vary"] = f"{existing}, Cookie"
        else:
            response.headers["Vary"] = "Cookie"
    return response

app.include_router(public_router)
app.include_router(reader_router)
app.include_router(messenger_router)


@app.api_route(
    "/mcp/public",
    methods=["GET", "POST", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
def redirect_public_mcp_trailing_slash(request: Request) -> RedirectResponse:
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/mcp/public/{query}", status_code=307)


if public_mcp_http_app is not None:
    app.mount("/mcp/public", public_mcp_http_app)
if mcp_http_app is not None:
    app.mount("/mcp", mcp_http_app)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).parent / "static")),
    name="static",
)


def require_owner(
    credentials: HTTPBasicCredentials | None = Depends(security),
) -> str:
    settings = get_settings()
    if not settings.review_password:
        raise HTTPException(
            status_code=503, detail="REVIEW_PASSWORD is not configured"
        )
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )

    user_ok = secrets.compare_digest(
        credentials.username.encode(), settings.review_username.encode()
    )
    pass_ok = secrets.compare_digest(
        credentials.password.encode(), settings.review_password.encode()
    )
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def require_same_origin(request: Request) -> None:
    """Cheap CSRF guard: browser POSTs must come from the newsletter origin."""
    settings = get_settings()
    origin = request.headers.get("origin")
    if not origin:
        return

    allowed = {settings.site_url.rstrip("/")}
    # Local development and tunnel access: also accept the request's own origin.
    allowed.add(str(request.base_url).rstrip("/"))

    if origin.rstrip("/") not in allowed:
        raise HTTPException(status_code=403, detail="Cross-origin request blocked")


def _notice_redirect(issue_id: str, message: str) -> RedirectResponse:
    return RedirectResponse(
        url=f"/review/{issue_id}?notice={quote(message)}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/review", response_class=HTMLResponse)
def review_index(
    request: Request, _: str = Depends(require_owner)
) -> HTMLResponse:
    status_filter = request.query_params.get("status", "all")
    if status_filter not in {
        "all",
        "draft",
        "approved",
        "sending",
        "sent",
        "failed",
        "partial",
        "skipped",
        "discarded",
    }:
        status_filter = "all"

    try:
        refresh_delivery_status()
    except Exception:
        log.warning("Delivery status refresh failed", exc_info=True)

    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status, count(*) AS n FROM issues GROUP BY status"
            )
            counts = {str(row["status"]): int(row["n"]) for row in cur.fetchall()}
            if status_filter == "all":
                cur.execute(
                    """
                    SELECT id, issue_date, channel, status, subject, created_at,
                           approved_at, sent_at, send_error
                    FROM issues
                    ORDER BY created_at DESC
                    LIMIT 100
                    """
                )
            else:
                cur.execute(
                    """
                    SELECT id, issue_date, channel, status, subject, created_at,
                           approved_at, sent_at, send_error
                    FROM issues
                    WHERE status = %s
                    ORDER BY created_at DESC
                    LIMIT 100
                    """,
                    (status_filter,),
                )
            rows = cur.fetchall()
    counts["all"] = sum(counts.values())
    return TEMPLATES.TemplateResponse(
        request,
        "review_list.html",
        {
            "rows": rows,
            "notice": request.query_params.get("notice"),
            "status_filter": status_filter,
            "counts": counts,
        },
    )


def _load_detail(conn, issue_id: str):
    row = load_issue(conn, issue_id)
    if not row:
        return None
    issue = issue_from_row(row)
    violations = format_violations(check_style(issue))
    style_errors = schema_errors(issue.as_contract_dict())
    opened = load_opened_pages(conn, issue_id)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT kind, recipient, provider, sent_at
            FROM send_log WHERE issue_id = %s ORDER BY sent_at DESC
            """,
            (issue_id,),
        )
        sends = cur.fetchall()
        cur.execute(
            "SELECT approved_by, approved_at FROM approvals WHERE issue_id = %s",
            (issue_id,),
        )
        approval = cur.fetchone()
    return {
        "row": row,
        "issue": issue,
        "violations": violations,
        "style_errors": style_errors,
        "opened": opened,
        "sends": sends,
        "approval": approval,
    }


@app.get("/review/{issue_id}", response_class=HTMLResponse)
def review_detail(
    request: Request,
    issue_id: str,
    _: str = Depends(require_owner),
) -> HTMLResponse:
    try:
        refresh_delivery_status(issue_id=issue_id)
    except Exception:
        log.warning("Delivery status refresh failed", exc_info=True)
    with connection("app") as conn:
        detail = _load_detail(conn, issue_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Issue not found")
    return TEMPLATES.TemplateResponse(
        request,
        "review_issue.html",
        {
            **detail,
            "notice": request.query_params.get("notice"),
            "form_error": None,
            "status_filter": detail["row"]["status"],
        },
    )


@app.get("/review/{issue_id}/preview", response_class=HTMLResponse)
def review_preview(
    issue_id: str, _: str = Depends(require_owner)
) -> HTMLResponse:
    settings = get_settings()
    with connection("app") as conn:
        row = load_issue(conn, issue_id)
    if not row:
        raise HTTPException(status_code=404, detail="Issue not found")
    issue = issue_from_row(row)
    # Preview is private, but the share block must show what recipients will
    # actually get: the canonical URL only for an issue the public site serves
    # (published status and a non-future date), otherwise the public homepage.
    share_url = public_issue_share_url(
        settings.site_url, issue.issue_date, row["status"]
    )
    fragment = render_issue_fragment(
        issue,
        unsubscribe_url=f"{settings.site_url.rstrip('/')}/subscription",
        site_url=settings.site_url,
        share_url=share_url,
    )
    return HTMLResponse(render_email_document(fragment, issue.subject))


@app.post("/review/{issue_id}/edit")
async def review_edit(
    request: Request,
    issue_id: str,
    _: str = Depends(require_owner),
) -> RedirectResponse:
    require_same_origin(request)
    form = await request.form()
    with connection("app") as conn:
        row = load_issue(conn, issue_id)
        if not row:
            raise HTTPException(status_code=404, detail="Issue not found")
        if row["status"] != "draft":
            raise HTTPException(status_code=409, detail="Only drafts can be edited")
        original = issue_from_row(row).as_contract_dict()

    data = dict(original)
    data["subject"] = str(form.get("subject", "")).strip()
    data["preheader"] = str(form.get("preheader", "")).strip()
    data["intro"] = str(form.get("intro", "")).strip()

    stories: list[dict] = []
    for index, old_story in enumerate(original["stories"]):
        story = {"id": old_story["id"]}
        for field in ("headline", "body", "why", "take", "source_url", "source_title"):
            story[field] = str(form.get(f"story-{index}-{field}", "")).strip()
        stories.append(story)
    data["stories"] = stories

    errors = schema_errors(data)
    if errors:
        with connection("app") as conn:
            detail = _load_detail(conn, issue_id)
        return TEMPLATES.TemplateResponse(
            request,
            "review_issue.html",
            {
                **detail,
                "notice": None,
                "form_error": "; ".join(errors[:8]),
                "status_filter": detail["row"]["status"],
            },
            status_code=400,
        )

    issue = validate_issue(data)
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE issues
                SET subject = %s, preheader = %s, intro = %s, stories = %s
                WHERE id = %s AND status = 'draft'
                """,
                (
                    issue.subject,
                    issue.preheader,
                    issue.intro,
                    Jsonb(issue.as_contract_dict()["stories"]),
                    issue_id,
                ),
            )
    return _notice_redirect(issue_id, "Draft saved.")


@app.post("/review/{issue_id}/test")
def review_test(
    request: Request,
    issue_id: str,
    _: str = Depends(require_owner),
) -> RedirectResponse:
    require_same_origin(request)
    try:
        send_test(issue_id)
        message = "Test email sent to the owner."
    except Exception as exc:
        log.exception("Test send failed")
        message = f"Test send failed: {exc}"
    return _notice_redirect(issue_id, message)


@app.post("/review/{issue_id}/approve")
def review_approve(
    request: Request,
    issue_id: str,
    _: str = Depends(require_owner),
) -> RedirectResponse:
    require_same_origin(request)
    try:
        approve_issue(issue_id)
        message = "Approved and published. Use Send when you are ready to email it."
    except ApprovalError as exc:
        message = f"Cannot approve: {exc}"
    except Exception as exc:
        log.exception("Approval failed")
        message = f"Approval failed: {exc}"
    return _notice_redirect(issue_id, message)


@app.post("/review/{issue_id}/send")
def review_send(
    request: Request,
    issue_id: str,
    _: str = Depends(require_owner),
) -> RedirectResponse:
    require_same_origin(request)
    try:
        started = send_issue(issue_id)
        if started:
            with connection("app") as conn:
                row = load_issue(conn, issue_id)
            if row and row["channel"] == "practice":
                message = "Practice email sent to the owner."
            else:
                message = (
                    "Send started. listmonk is delivering now; refresh to see "
                    "the final status."
                )
        else:
            message = "Nothing was started. Check the last send error, then try again."
    except Exception as exc:
        log.exception("Send now failed")
        message = f"Send failed: {exc}"
    return _notice_redirect(issue_id, message)


@app.post("/review/{issue_id}/refresh")
def review_refresh(
    request: Request,
    issue_id: str,
    _: str = Depends(require_owner),
) -> RedirectResponse:
    require_same_origin(request)
    try:
        completed = refresh_delivery_status(issue_id=issue_id)
        with connection("app") as conn:
            row = load_issue(conn, issue_id)
        status = str(row["status"]) if row else ""
        if status == "sent":
            message = "Delivery finished; this issue is marked sent."
        elif status == "failed":
            detail = (
                str(row["send_error"])
                if row and row["send_error"]
                else "no recipients were delivered."
            )
            message = f"Delivery failed: {detail}"
        elif status == "partial":
            detail = (
                str(row["send_error"])
                if row and row["send_error"]
                else "some recipients failed."
            )
            message = f"Delivery partially completed: {detail}"
        elif status == "skipped":
            detail = (
                str(row["send_error"])
                if row and row["send_error"]
                else "all recipients were excluded by consent or eligibility checks."
            )
            message = f"Delivery skipped: {detail}"
        elif completed:
            message = "Delivery status updated."
        else:
            message = "listmonk is still delivering. Check again shortly."
    except Exception as exc:
        log.exception("Delivery status refresh failed")
        message = f"Status refresh failed: {exc}"
    return _notice_redirect(issue_id, message)


@app.post("/review/{issue_id}/discard")
def review_discard(
    request: Request,
    issue_id: str,
    _: str = Depends(require_owner),
) -> RedirectResponse:
    require_same_origin(request)
    discarded = discard_issue(issue_id)
    message = "Draft discarded." if discarded else "Only drafts can be discarded."
    return _notice_redirect(issue_id, message)


@app.post("/review/{issue_id}/withdraw")
def review_withdraw(
    request: Request,
    issue_id: str,
    _: str = Depends(require_owner),
) -> RedirectResponse:
    require_same_origin(request)
    withdrawn = withdraw_issue(issue_id)
    message = (
        "Approval withdrawn; the issue will not send."
        if withdrawn
        else "Only an approved, unsent issue can be withdrawn."
    )
    return _notice_redirect(issue_id, message)


# --- Public sign-up ---------------------------------------------------------

_signup_hits: dict[str, list[float]] = {}


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        # Caddy appends the real peer address, so the last entry is the one we
        # can trust. The leftmost entry is client-supplied and spoofable.
        parts = [part.strip() for part in forwarded.split(",") if part.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"


def _rate_limited(ip: str) -> bool:
    now = time.time()
    hits = [hit for hit in _signup_hits.get(ip, []) if now - hit < 3600]
    if len(hits) >= 5:
        _signup_hits[ip] = hits
        return True
    hits.append(now)
    _signup_hits[ip] = hits
    return False


@app.post("/api/signup")
async def signup(request: Request) -> JSONResponse:
    ip = _client_ip(request)
    if _rate_limited(ip):
        return JSONResponse(
            {"ok": False, "message": "Too many attempts. Try again later."},
            status_code=429,
        )

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            {"ok": False, "message": "Invalid request."}, status_code=400
        )
    if not isinstance(payload, dict):
        return JSONResponse(
            {"ok": False, "message": "Invalid request."}, status_code=400
        )

    email = str(payload.get("email", "")).strip().lower()
    name = str(payload.get("name", "")).strip()[:120]
    company = str(payload.get("company", "")).strip()  # honeypot

    if company:
        return JSONResponse({"ok": True, "message": "Check your inbox to confirm."})

    ip_hash = hashlib.sha256(ip.encode()).hexdigest()[:32]
    try:
        result = subscribe_email(email, name, ip_hash=ip_hash, source="web")
    except SignupRejected as exc:
        return JSONResponse(
            {"ok": False, "message": str(exc)}, status_code=400
        )
    except SignupUnavailable as exc:
        log.error("Signup unavailable: %s", exc)
        return JSONResponse(
            {"ok": False, "message": str(exc)}, status_code=503
        )
    return JSONResponse(result)

