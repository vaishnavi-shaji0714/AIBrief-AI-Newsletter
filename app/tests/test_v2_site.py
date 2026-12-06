from datetime import date, datetime, timezone

from newsletter.public_site import (
    _issue_json,
    _issue_markdown,
    _issue_text,
    _search_pattern,
)
from newsletter.signup import valid_email


def _row() -> dict:
    return {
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
                "source_url": "https://example.com/a?x=1&y=2",
                "source_title": "Example & Co",
            }
        ],
    }


def test_markdown_contains_story_and_source() -> None:
    text = _issue_markdown(_row())
    assert "# A model ships; a tool changes" in text
    assert "## A model ships" in text
    assert "**Why it matters:** Why text." in text
    assert "https://example.com/a?x=1&y=2" in text
    assert text.endswith("\n")


def test_issue_json_has_public_urls() -> None:
    data = _issue_json(_row())
    assert data["issue_date"] == "2026-12-03"
    assert data["url"].endswith("/archive/2026-12-03")
    assert data["markdown_url"].endswith("/archive/2026-12-03.md")
    assert data["json_url"].endswith("/archive/2026-12-03.json")
    assert data["read_minutes"] >= 1
    assert data["sent_at"].startswith("2026-12-03T08:00")


def test_search_pattern_escapes_like_metacharacters() -> None:
    assert _search_pattern("100%_x\\") == "%100\\%\\_x\\\\%"


def test_plain_text_has_no_markdown_markers() -> None:
    text = _issue_text(_row())
    assert "# A model ships" not in text
    assert "**Why it matters:**" not in text
    assert "Why it matters: Why text." in text
    assert "https://example.com/a?x=1&y=2" in text


def test_email_validation() -> None:
    assert valid_email("reader@example.com")
    assert not valid_email("not-an-email")
    assert not valid_email("reader@example")
    assert not valid_email("reader@example.com\n")
