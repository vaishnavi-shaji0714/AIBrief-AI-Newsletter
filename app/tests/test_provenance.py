from __future__ import annotations

from datetime import date, datetime, timezone

from newsletter.checks.link_check import OpenedPage, provenance_errors
from newsletter.models import Issue


def make_issue(source_urls: list[str]) -> Issue:
    stories = []
    for index, url in enumerate(source_urls):
        stories.append(
            {
                "id": f"story-{index}",
                "headline": "A new small model ships at a lower price",
                "body": "b" * 400,
                "why": "w" * 150,
                "take": "t" * 100,
                "source_url": url,
                "source_title": "Small model release",
            }
        )
    return Issue.model_validate(
        {
            "issue_date": date(2026, 12, 5),
            "subject": "A smaller model ships at a lower price",
            "preheader": "One API change that lowers the cost of a workload.",
            "intro": "i" * 150,
            "stories": stories,
            "generated_at": datetime(2026, 12, 5, 5, 30, tzinfo=timezone.utc),
            "model": "provider/model",
        }
    )


def test_provenance_accepts_opened_url_with_fragment_and_slash() -> None:
    issue = make_issue(
        [
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com/c",
        ]
    )
    opened = [
        OpenedPage(
            url=url + "/#section",
            final_url=url + "/",
            status_code=200,
        )
        for url in ("https://example.com/a", "https://example.com/b", "https://example.com/c")
    ]
    assert provenance_errors(issue, opened) == []


def test_provenance_rejects_unopened_source() -> None:
    issue = make_issue(
        [
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com/never-opened",
        ]
    )
    opened = [
        OpenedPage(url="https://example.com/a", final_url="https://example.com/a", status_code=200),
        OpenedPage(url="https://example.com/b", final_url="https://example.com/b", status_code=200),
    ]
    errors = provenance_errors(issue, opened)
    assert errors and "never-opened" in errors[0]
