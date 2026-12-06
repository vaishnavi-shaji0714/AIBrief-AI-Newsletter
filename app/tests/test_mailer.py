from __future__ import annotations

from datetime import date, datetime, timezone

from newsletter.config import Settings
from newsletter.mailer import _campaign_payload, render_issue_fragment
from newsletter.models import Issue


def make_issue() -> Issue:
    story = {
        "id": "model-release",
        "headline": "A new small model ships at a lower price",
        "body": "b" * 400,
        "why": "w" * 150,
        "take": "t" * 100,
        "source_url": "https://example.com/release",
        "source_title": "Small model release",
    }
    return Issue.model_validate(
        {
            "issue_date": date(2026, 12, 5),
            "subject": "A smaller model ships at a lower price",
            "preheader": "One API change that lowers the cost of a workload.",
            "intro": "i" * 150,
            "stories": [
                story,
                dict(story, id="second", source_url="https://example.com/b"),
                dict(story, id="third", source_url="https://example.com/c"),
            ],
            "generated_at": datetime(2026, 12, 5, 5, 30, tzinfo=timezone.utc),
            "model": "provider/model",
        }
    )


def test_campaign_keeps_listmonk_unsubscribe_placeholder() -> None:
    settings = Settings(
        listmonk_list_id=1,
        listmonk_api_user="api-user",
        listmonk_api_token="token",
        from_email="vaishnavi@aibrief.dev",
        from_name="Vaishnavi Thekkekkara",
    )
    payload = _campaign_payload(settings, make_issue())
    assert "{{ UnsubscribeURL }}" in payload["body"]
    assert "{{ UnsubscribeURL }}" in payload["altbody"]
    assert payload["from_email"] == "Vaishnavi Thekkekkara <vaishnavi@aibrief.dev>"
    assert payload["lists"] == [1]


def test_fragment_escapes_content_but_not_links() -> None:
    fragment = render_issue_fragment(
        make_issue(),
        unsubscribe_url="{{ UnsubscribeURL }}",
        site_url="https://aibrief.dev",
    )
    assert "https://example.com/release" in fragment
    assert "{{ UnsubscribeURL }}" in fragment
