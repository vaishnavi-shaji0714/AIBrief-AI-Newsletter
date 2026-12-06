from datetime import date, datetime, timezone

from fastapi.testclient import TestClient

import newsletter.public_site as site
import newsletter.review as review
from newsletter.config import get_settings

ROW = {
    "id": "00000000-0000-0000-0000-000000000000",
    "issue_date": date(2026, 12, 3),
    "subject": "A model ships; a tool changes",
    "preheader": "The short version of what changed.",
    "intro": "Intro text for the issue.",
    "sent_at": datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc),
    "stories": [
        {
            "id": "story-one",
            "headline": "A model ships",
            "body": "Body text.",
            "why": "Why text.",
            "take": "Take text.",
            "source_url": "https://example.com/a",
            "source_title": "Example",
        }
    ],
}


def _fake_issue_rows(limit: int, offset: int = 0):
    return [ROW][:limit]


def _fake_issue_by_date(wanted: date):
    return ROW if wanted == date(2026, 12, 3) else None


def _fake_search(query: str, limit: int = 50):
    return [ROW] if query else []


def test_public_routes_render(monkeypatch) -> None:
    monkeypatch.setattr(site, "_issue_rows", _fake_issue_rows)
    monkeypatch.setattr(site, "_issue_count", lambda: 1)
    monkeypatch.setattr(site, "_issue_by_date", _fake_issue_by_date)
    monkeypatch.setattr(site, "_neighbours", lambda wanted: (None, None))
    monkeypatch.setattr(site, "search_issues", _fake_search)
    monkeypatch.setattr(review, "init_pool", lambda *args, **kwargs: None)
    monkeypatch.setattr(review, "start_scheduler", lambda: None)
    monkeypatch.setattr(review, "shutdown_scheduler", lambda: None)
    monkeypatch.setattr(review, "close_pools", lambda: None)

    with TestClient(review.app) as client:
        for path in [
            "/",
            "/archive",
            "/archive/2026-12-03",
            "/archive/2026-12-03.md",
            "/archive/2026-12-03.json",
            "/about",
            "/how",
            "/search?q=model",
            "/llms.txt",
            "/feed.json",
            "/rss.xml",
            "/sitemap.xml",
            "/privacy",
            "/login",
        ]:
            response = client.get(path)
            assert response.status_code == 200, path

        assert client.get("/account", follow_redirects=False).status_code == 303
        assert "text/markdown" in client.get("/archive/2026-12-03.md").headers["content-type"]
        assert client.get("/archive/2026-12-03.json").json()["issue_date"] == "2026-12-03"
        assert "The AI Brief" in client.get("/llms.txt").text

        monkeypatch.setattr(get_settings(), "mcp_token", "test-token")
        assert client.get("/mcp/").status_code == 401
        assert (
            client.get(
                "/mcp/", headers={"Authorization": "Bearer wrong"}
            ).status_code
            == 401
        )
