"""MCP server for The AI Brief.

The private server can read the archive, collect feeds, create drafts, and add
subscribers. The public server exposes only published-content reads. Neither
server can send email; the send path requires owner approval in the review page.

Run over stdio with:

    python -m newsletter.mcp_server

The private server is mounted at /mcp and protected by MCP_TOKEN on HTTPS
deployments. The separate public server is mounted at /mcp/public.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from collections import deque
from datetime import date
from typing import Annotated, Any
from urllib.parse import urlparse

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from newsletter.config import get_settings
from newsletter.db import close_pools, connection, init_pool
from newsletter.public_site import (
    _canonical_issue,
    _issue_by_date,
    _issue_json,
    _issue_rows,
    _read_minutes,
    _stories,
    search_issues as _search_issues,
)

log = logging.getLogger(__name__)

mcp = MCPServer("The AI Brief")
public_mcp = MCPServer(
    "The AI Brief Public",
    description="Read-only access to published AIBrief newsletter issues.",
)

_pools_ready = False


def _ensure_public_pool() -> None:
    settings = get_settings()
    init_pool("app", settings.database_url, max_size=2)


def _ensure_pools() -> None:
    global _pools_ready
    if _pools_ready:
        return
    settings = get_settings()
    init_pool("app", settings.database_url)
    init_pool("agent", settings.agent_database_url)
    _pools_ready = True


def _summary(row: dict) -> dict[str, Any]:
    stories = _stories(row)
    return {
        "issue_date": row["issue_date"].isoformat(),
        "subject": row["subject"],
        "preheader": row["preheader"],
        "url": _canonical_issue(row["issue_date"]),
        "markdown_url": f"{_canonical_issue(row['issue_date'])}.md",
        "json_url": f"{_canonical_issue(row['issue_date'])}.json",
        "read_minutes": _read_minutes(row["intro"], stories),
        "story_count": len(stories),
    }


def _full_issue(row: dict) -> dict[str, Any]:
    data = _summary(row)
    data.update(
        {
            "intro": row["intro"],
            "stories": _stories(row),
            "sent_at": row["sent_at"].isoformat() if row["sent_at"] else None,
        }
    )
    return data


def _review_url(issue_id: str) -> str:
    return f"{get_settings().site_url.rstrip('/')}/review/{issue_id}"


READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(
    read_only_hint=False,
    open_world_hint=True,
    destructive_hint=False,
    idempotent_hint=False,
)


@mcp.tool(annotations=READ)
def list_issues(
    limit: Annotated[int, Field(ge=1, le=50, description="Maximum issues to return.")] = 10,
) -> list[dict[str, Any]]:
    """List published issues, newest first."""
    _ensure_pools()
    return [_summary(row) for row in _issue_rows(limit)]


@mcp.tool(annotations=READ)
def get_issue(
    issue_date: Annotated[
        str, Field(description="Issue date as YYYY-MM-DD. Empty returns the latest issue.")
    ] = "",
) -> dict[str, Any]:
    """Read one published issue, including every story and source."""
    _ensure_pools()
    if issue_date:
        try:
            wanted = date.fromisoformat(issue_date)
        except ValueError as exc:
            raise ValueError("issue_date must be YYYY-MM-DD") from exc
        row = _issue_by_date(wanted)
    else:
        rows = _issue_rows(1)
        row = rows[0] if rows else None
    if not row:
        raise ValueError("No published issue found for that date")
    return _full_issue(row)


@mcp.tool(annotations=READ)
def search_issues(
    query: Annotated[str, Field(min_length=1, max_length=120, description="Words to search for.")],
    limit: Annotated[int, Field(ge=1, le=50, description="Maximum issues to return.")] = 10,
) -> list[dict[str, Any]]:
    """Search published issues by subject, intro, story text, or source title."""
    _ensure_pools()
    return [_summary(row) for row in _search_issues(query, limit=limit)]


@public_mcp.tool(name="list_issues", annotations=READ)
def public_list_issues(
    limit: Annotated[
        int, Field(ge=1, le=20, description="Maximum issues to return.")
    ] = 10,
) -> list[dict[str, Any]]:
    """List published live issues, newest first."""
    _ensure_public_pool()
    return [
        _summary(row)
        for row in _issue_rows(limit, statement_timeout_ms=5_000)
    ]


@public_mcp.tool(name="get_issue", annotations=READ)
def public_get_issue(
    issue_date: Annotated[
        str,
        Field(
            max_length=10,
            description="Issue date as YYYY-MM-DD. Empty returns the latest issue.",
        ),
    ] = "",
) -> dict[str, Any]:
    """Read one published live issue, including its stories and sources."""
    _ensure_public_pool()
    if issue_date:
        try:
            wanted = date.fromisoformat(issue_date)
        except ValueError as exc:
            raise ValueError("issue_date must be YYYY-MM-DD") from exc
        row = _issue_by_date(wanted, statement_timeout_ms=5_000)
    else:
        rows = _issue_rows(1, statement_timeout_ms=5_000)
        row = rows[0] if rows else None
    if not row:
        raise ValueError("No published issue found for that date")
    result = _issue_json(row)
    result.pop("sent_at", None)
    return result


@public_mcp.tool(name="search_issues", annotations=READ)
def public_search_issues(
    query: Annotated[
        str, Field(min_length=1, max_length=120, description="Words to search for.")
    ],
    limit: Annotated[
        int, Field(ge=1, le=20, description="Maximum issues to return.")
    ] = 10,
) -> list[dict[str, Any]]:
    """Search published live issues by subject, story, or source title."""
    _ensure_public_pool()
    return [
        _summary(row)
        for row in _search_issues(
            query, limit=limit, statement_timeout_ms=5_000
        )
    ]


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        open_world_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
    )
)
def collect_feeds() -> list[dict[str, Any]]:
    """Fetch the configured RSS and Atom feeds into the item pool."""
    _ensure_pools()
    from newsletter.collector import collect

    return [
        {
            "feed_url": result.feed_url,
            "inserted": result.inserted,
            "error": result.error,
        }
        for result in collect()
    ]


@mcp.tool(annotations=WRITE)
def create_draft(
    issue_date: Annotated[
        str, Field(description="Issue date as YYYY-MM-DD. Empty uses today.")
    ] = "",
) -> dict[str, Any]:
    """Run collect, research, write, and checks to create a draft for review."""
    _ensure_pools()
    from newsletter.pipeline import run_pipeline

    day = None
    if issue_date:
        try:
            day = date.fromisoformat(issue_date)
        except ValueError as exc:
            raise ValueError("issue_date must be YYYY-MM-DD") from exc
    issue_id = run_pipeline(day)
    return {
        "issue_id": issue_id,
        "status": "draft",
        "review_url": _review_url(issue_id),
        "message": (
            "Draft created. A human must read and approve it in the review page "
            "before the send path will accept it."
        ),
    }


@mcp.tool(annotations=READ)
def list_drafts() -> list[dict[str, Any]]:
    """List drafts waiting for the owner's review."""
    _ensure_pools()
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, issue_date, channel, status, subject, created_at
                FROM issues
                WHERE status = 'draft'
                ORDER BY created_at DESC
                LIMIT 20
                """
            )
            rows = cur.fetchall()
    return [
        {
            "issue_id": str(row["id"]),
            "issue_date": row["issue_date"].isoformat(),
            "channel": row["channel"],
            "status": row["status"],
            "subject": row["subject"],
            "created_at": row["created_at"].isoformat(),
            "review_url": _review_url(str(row["id"])),
        }
        for row in rows
    ]


@mcp.tool(annotations=READ)
def get_issue_status(
    issue_id: Annotated[str, Field(min_length=36, max_length=36, description="Issue UUID.")],
) -> dict[str, Any]:
    """Read one issue's status, approval, and send time."""
    _ensure_pools()
    try:
        with connection("app") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, issue_date, channel, status, subject, created_at,
                           approved_at, sent_at, send_error
                    FROM issues WHERE id = %s
                    """,
                    (issue_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError("Issue not found")
                cur.execute(
                    "SELECT approved_by, approved_at FROM approvals WHERE issue_id = %s",
                    (issue_id,),
                )
                approval = cur.fetchone()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("issue_id must be a valid issue UUID") from exc

    return {
        "issue_id": str(row["id"]),
        "issue_date": row["issue_date"].isoformat(),
        "channel": row["channel"],
        "status": row["status"],
        "subject": row["subject"],
        "created_at": row["created_at"].isoformat(),
        "approved_at": row["approved_at"].isoformat() if row["approved_at"] else None,
        "sent_at": row["sent_at"].isoformat() if row["sent_at"] else None,
        "send_error": row["send_error"],
        "approval": (
            {
                "approved_by": approval["approved_by"],
                "approved_at": approval["approved_at"].isoformat(),
            }
            if approval
            else None
        ),
        "review_url": _review_url(str(row["id"])),
    }


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        open_world_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
    )
)
def subscribe_email(
    email: Annotated[str, Field(min_length=3, max_length=254, description="Email address.")],
    name: Annotated[str, Field(max_length=120, description="Optional first name.")] = "",
) -> dict[str, Any]:
    """Add an address to the double opt-in subscriber list."""
    _ensure_pools()
    from newsletter.signup import SignupError, subscribe

    try:
        return subscribe(email, name, source="mcp")
    except SignupError as exc:
        raise ValueError(str(exc)) from exc


def _transport_security() -> TransportSecuritySettings:
    settings = get_settings()
    netloc = urlparse(settings.site_url).netloc or "localhost"
    hosts = [
        netloc,
        f"{netloc}:*",
        "localhost",
        "localhost:*",
        "127.0.0.1",
        "127.0.0.1:*",
        "testserver",
    ]
    return TransportSecuritySettings(
        allowed_hosts=hosts,
        allowed_origins=[settings.site_url.rstrip("/")],
    )


class MCPTokenMiddleware:
    """Require a bearer token on HTTPS and whenever MCP_TOKEN is configured."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            settings = get_settings()
            token = settings.mcp_token
            if not token and settings.site_url.startswith("https://"):
                body = b'{"error":"mcp_not_configured"}'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 503,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
            if token:
                headers = {
                    key.decode("latin-1").lower(): value.decode("latin-1")
                    for key, value in scope.get("headers", [])
                }
                supplied = headers.get("x-mcp-token", "")
                authorization = headers.get("authorization", "")
                if authorization.lower().startswith("bearer "):
                    supplied = authorization[7:].strip()
                if not secrets.compare_digest(supplied, token):
                    body = b'{"error":"unauthorized"}'
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 401,
                            "headers": [
                                (b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()),
                            ],
                        }
                    )
                    await send({"type": "http.response.body", "body": body})
                    return
        await self.app(scope, receive, send)


class PublicMCPProtection:
    """Bound anonymous request volume and duration per warm serverless instance."""

    def __init__(
        self,
        app,
        *,
        max_requests: int = 120,
        window_seconds: float = 60,
        timeout_seconds: float = 10,
    ) -> None:
        self.app = app
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.timeout_seconds = timeout_seconds
        self._request_times: deque[float] = deque()
        self._lock = threading.Lock()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        now = time.monotonic()
        retry_after = None
        with self._lock:
            while (
                self._request_times
                and now - self._request_times[0] >= self.window_seconds
            ):
                self._request_times.popleft()
            if len(self._request_times) >= self.max_requests:
                retry_after = max(
                    1,
                    int(self.window_seconds - (now - self._request_times[0])),
                )
            else:
                self._request_times.append(now)
        if retry_after is not None:
            await self._respond(
                send,
                429,
                b'{"error":"rate_limited"}',
                [(b"retry-after", str(retry_after).encode())],
            )
            return

        response_started = False

        async def send_with_timeout(message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await asyncio.wait_for(
                self.app(scope, receive, send_with_timeout),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError:
            if not response_started:
                await self._respond(send, 504, b'{"error":"request_timeout"}')

    @staticmethod
    async def _respond(
        send,
        status_code: int,
        body: bytes,
        extra_headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"),
        ]
        if extra_headers:
            headers.extend(extra_headers)
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})


http_app = MCPTokenMiddleware(
    mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        max_request_body_size=65_536,
        transport_security=_transport_security(),
    )
)
public_http_app = PublicMCPProtection(
    public_mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        max_request_body_size=16_384,
        transport_security=_transport_security(),
    )
)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    _ensure_pools()
    try:
        mcp.run("stdio")
    finally:
        close_pools()


if __name__ == "__main__":
    main()
