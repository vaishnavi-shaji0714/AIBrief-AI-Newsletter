from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, contextmanager
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

import newsletter.mcp_server as mcp_server
import newsletter.public_site as public_site
import newsletter.review as review
from newsletter.config import get_settings

ISSUE_DATE = date(2026, 12, 9)
PUBLISHED_ROW = {
    "id": UUID("00000000-0000-0000-0000-000000000001"),
    "issue_date": ISSUE_DATE,
    "subject": "Public model update",
    "preheader": "A public summary.",
    "intro": "Published issue introduction.",
    "stories": [
        {
            "headline": "A model ships",
            "body": "Public story body.",
            "why": "Public context.",
            "take": "Public takeaway.",
            "source_url": "https://example.com/model",
            "source_title": "Example source",
        }
    ],
    "sent_at": datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc),
}


@pytest.fixture
def safe_review_app(monkeypatch) -> None:
    monkeypatch.setattr(review, "init_pool", lambda *args, **kwargs: None)
    monkeypatch.setattr(review, "close_pools", lambda: None)
    monkeypatch.setattr(review, "start_scheduler", lambda: None)
    monkeypatch.setattr(review, "shutdown_scheduler", lambda: None)
    monkeypatch.setattr(get_settings(), "enable_scheduler", False)


@pytest.fixture
def public_content(monkeypatch, safe_review_app) -> None:
    monkeypatch.setattr(mcp_server, "_ensure_public_pool", lambda: None)
    monkeypatch.setattr(mcp_server, "_ensure_pools", lambda: None)

    def rows(limit: int, offset: int = 0, **_kwargs):
        return [PUBLISHED_ROW][offset : offset + limit]

    def issue_by_date(wanted: date, **_kwargs):
        return PUBLISHED_ROW if wanted == ISSUE_DATE else None

    def search(query: str, limit: int = 50, **_kwargs):
        return [PUBLISHED_ROW][:limit] if "model" in query.lower() else []

    monkeypatch.setattr(mcp_server, "_issue_rows", rows)
    monkeypatch.setattr(mcp_server, "_issue_by_date", issue_by_date)
    monkeypatch.setattr(mcp_server, "_search_issues", search)


async def _public_protocol_lifecycle() -> dict[str, Any]:
    session_headers: list[str | None] = []

    async def record_response(response: httpx.Response) -> None:
        session_headers.append(response.headers.get("mcp-session-id"))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=review.app),
        base_url="http://testserver",
        event_hooks={"response": [record_response]},
    ) as client:
        async with streamable_http_client(
            "http://testserver/mcp/public/",
            http_client=client,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                initialized = await session.initialize()
                tools = await session.list_tools()
                listed = await session.call_tool("list_issues", {"limit": 5})
                searched = await session.call_tool(
                    "search_issues", {"query": "model", "limit": 5}
                )
                fetched = await session.call_tool(
                    "get_issue", {"issue_date": ISSUE_DATE.isoformat()}
                )
                unpublished = await session.call_tool(
                    "get_issue", {"issue_date": "2026-12-10"}
                )
                privileged = {
                    "collect_feeds": await session.call_tool("collect_feeds"),
                    "create_draft": await session.call_tool(
                        "create_draft", {"issue_date": ISSUE_DATE.isoformat()}
                    ),
                    "list_drafts": await session.call_tool("list_drafts"),
                    "get_issue_status": await session.call_tool(
                        "get_issue_status",
                        {"issue_id": "00000000-0000-0000-0000-000000000001"},
                    ),
                    "subscribe_email": await session.call_tool(
                        "subscribe_email", {"email": "public@example.com"}
                    ),
                }
                resources = await session.list_resources()
                prompts = await session.list_prompts()
                return {
                    "tool_names": [tool.name for tool in tools.tools],
                    "tool_schemas": {
                        tool.name: tool.model_dump(by_alias=True)["inputSchema"]
                        for tool in tools.tools
                    },
                    "listed": str(listed),
                    "searched": str(searched),
                    "fetched_error": fetched.is_error,
                    "protocol_version": initialized.protocol_version,
                    "fetched": str(fetched),
                    "unpublished_error": unpublished.is_error,
                    "privileged_errors": {
                        name: result.is_error for name, result in privileged.items()
                    },
                    "has_resources": bool(resources.resources),
                    "has_prompts": bool(prompts.prompts),
                    "has_session_id": any(session_headers),
                }


async def _private_protocol_lifecycle() -> tuple[list[str], str, bool]:
    session_headers: list[str | None] = []

    async def record_response(response: httpx.Response) -> None:
        session_headers.append(response.headers.get("mcp-session-id"))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=review.app),
        base_url="http://testserver",
        headers={"Authorization": "Bearer test-evaluation-token"},
        event_hooks={"response": [record_response]},
    ) as client:
        async with streamable_http_client(
            "http://testserver/mcp/",
            http_client=client,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
                result = await session.call_tool("list_issues", {"limit": 1})
                return (
                    [tool.name for tool in tools.tools],
                    str(result),
                    not any(session_headers),
                )


async def _protocol_lifecycles() -> tuple[
    dict[str, Any], tuple[list[str], str, bool], str
]:
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(mcp_server.public_mcp.session_manager.run())
        await stack.enter_async_context(mcp_server.mcp.session_manager.run())
        public_result = await _public_protocol_lifecycle()
        private_result = await _private_protocol_lifecycle()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=review.app),
            base_url="http://testserver",
        ) as client:
            protocol_headers = {
                "Accept": "application/json, text/event-stream",
            }
            initialized = await client.post(
                "/mcp/public/",
                headers=protocol_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "compatibility-test", "version": "1"},
                    },
                },
            )
            protocol_version = initialized.json()["result"]["protocolVersion"]
            await client.post(
                "/mcp/public/",
                headers=protocol_headers,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                    "params": {},
                },
            )
            tools = await client.post(
                "/mcp/public/",
                headers=protocol_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/list",
                    "params": {},
                },
            )
            no_slash = await client.get("/mcp/public", follow_redirects=False)
            origin_rejected = await client.post(
                "/mcp/public/",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "origin-test", "version": "1"},
                    },
                },
                headers={"Origin": "https://untrusted.example"},
            )
        public_result["slash_status"] = no_slash.status_code
        public_result["slash_location"] = no_slash.headers["location"]
        public_result["origin_status"] = origin_rejected.status_code
        public_result["protocol_2025_tools"] = [
            tool["name"] for tool in tools.json()["result"]["tools"]
        ]
        return public_result, private_result, protocol_version


def test_mcp_protocol_lifecycles_and_public_tool_isolation(
    monkeypatch, public_content
) -> None:
    monkeypatch.setattr(get_settings(), "mcp_token", "test-evaluation-token")
    public_result, private_result, legacy_protocol_version = asyncio.run(
        _protocol_lifecycles()
    )
    private_tool_names, private_output, private_stateless = private_result

    assert sorted(public_result["tool_names"]) == [
        "get_issue",
        "list_issues",
        "search_issues",
    ]
    assert (
        public_result["tool_schemas"]["list_issues"]["properties"]["limit"][
            "maximum"
        ]
        == 20
    )
    assert (
        public_result["tool_schemas"]["search_issues"]["properties"]["query"][
            "maxLength"
        ]
        == 120
    )
    assert (
        public_result["tool_schemas"]["get_issue"]["properties"]["issue_date"][
            "maxLength"
        ]
        == 10
    )
    assert public_result["protocol_version"]
    assert legacy_protocol_version == "2025-03-26"
    assert public_result["protocol_2025_tools"] == [
        "list_issues",
        "get_issue",
        "search_issues",
    ]
    assert "Public model update" in public_result["listed"]
    assert "Public model update" in public_result["searched"]
    assert not public_result["fetched_error"]
    assert "Public story body." in public_result["fetched"]
    assert "sent_at" not in public_result["fetched"]
    assert "created_at" not in public_result["fetched"]
    assert "channel" not in public_result["fetched"]
    assert public_result["unpublished_error"]
    assert all(public_result["privileged_errors"].values())
    assert not public_result["has_resources"]
    assert not public_result["has_prompts"]
    assert not public_result["has_session_id"]
    assert public_result["slash_status"] == 307
    assert public_result["slash_location"].endswith("/mcp/public/")
    assert public_result["origin_status"] == 403
    assert sorted(private_tool_names) == sorted(
        [
            "list_issues",
            "get_issue",
            "search_issues",
            "collect_feeds",
            "create_draft",
            "list_drafts",
            "get_issue_status",
            "subscribe_email",
        ]
    )
    assert "Public model update" in private_output
    assert private_stateless


def test_private_mcp_rejects_missing_and_wrong_tokens(
    monkeypatch, safe_review_app
) -> None:
    monkeypatch.setattr(get_settings(), "mcp_token", "expected-token")

    with TestClient(review.app) as client:
        assert client.get("/mcp/").status_code == 401
        assert (
            client.get(
                "/mcp/", headers={"Authorization": "Bearer wrong-token"}
            ).status_code
            == 401
        )


def test_production_missing_token_warning_matches_fail_closed_behavior(
    monkeypatch, caplog
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "site_url", "https://aibrief.example")
    monkeypatch.setattr(settings, "mcp_token", "")
    monkeypatch.setattr(review, "init_pool", lambda *args, **kwargs: None)
    monkeypatch.setattr(review, "close_pools", lambda: None)
    monkeypatch.setattr(review, "shutdown_scheduler", lambda: None)
    monkeypatch.setattr(review, "start_scheduler", lambda: None)
    monkeypatch.setattr(settings, "enable_scheduler", False)

    with caplog.at_level("WARNING"), TestClient(review.app) as client:
        assert client.get("/mcp/").status_code == 503

    assert "/mcp is disabled (503) for HTTPS deployments" in caplog.text
    assert "unauthenticated" not in caplog.text


def test_public_read_queries_filter_channel_date_and_bound_execution(
    monkeypatch,
) -> None:
    statements: list[tuple[str, tuple | None]] = []

    class Cursor:
        rowcount = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, query: str, params=None) -> None:
            statements.append((query, params))

        def fetchall(self):
            return []

        def fetchone(self):
            return None

    class Connection:
        def cursor(self):
            return Cursor()

    @contextmanager
    def fake_connection(_name: str):
        yield Connection()

    monkeypatch.setattr(public_site, "connection", fake_connection)
    public_site._issue_rows(10, statement_timeout_ms=5_000)
    public_site._issue_by_date(ISSUE_DATE, statement_timeout_ms=5_000)
    public_site.search_issues("model", statement_timeout_ms=5_000)

    queries = [query for query, _params in statements]
    selects = [query for query in queries if "SELECT id, issue_date" in query]
    assert len(selects) == 3
    assert all("channel = 'live'" in query for query in selects)
    assert all("status IN" in query for query in selects)
    assert all("issue_date <= CURRENT_DATE" in query for query in selects)
    timeout_params = [
        params
        for query, params in statements
        if "set_config('statement_timeout'" in query
    ]
    assert timeout_params == [("5000ms",)] * 3


def test_public_mcp_protection_rate_and_timeout() -> None:
    async def run() -> tuple[int, int]:
        async def ok_app(_scope, _receive, send):
            await send(
                {"type": "http.response.start", "status": 200, "headers": []}
            )
            await send({"type": "http.response.body", "body": b"ok"})

        async def slow_app(_scope, _receive, _send):
            await asyncio.sleep(0.02)

        async def status(protection: mcp_server.PublicMCPProtection) -> int:
            messages = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                messages.append(message)

            await protection(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/",
                    "headers": [],
                },
                receive,
                send,
            )
            return messages[0]["status"]

        rate_limiter = mcp_server.PublicMCPProtection(
            ok_app, max_requests=1, window_seconds=60
        )
        first_status = await status(rate_limiter)
        second_status = await status(rate_limiter)
        timeout_status = await status(
            mcp_server.PublicMCPProtection(slow_app, timeout_seconds=0.001),
        )
        return first_status, second_status, timeout_status

    first, limited, timed_out = asyncio.run(run())
    assert first == 200
    assert limited == 429
    assert timed_out == 504
