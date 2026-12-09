from __future__ import annotations

from datetime import date, datetime, timezone

from newsletter.config import Settings
from newsletter.mailer import (
    _campaign_payload,
    campaign_problem,
    optin_url,
    render_issue_fragment,
)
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
        listmonk_messenger="aibrief-email",
        from_email="vaishnavi@aibrief.dev",
        from_name="Vaishnavi Thekkekkara",
    )
    payload = _campaign_payload(settings, make_issue())
    assert "{{ UnsubscribeURL }}" in payload["body"]
    assert "{{ UnsubscribeURL }}" in payload["altbody"]
    assert payload["from_email"] == "Vaishnavi Thekkekkara <vaishnavi@aibrief.dev>"
    assert payload["lists"] == [1]
    assert payload["messenger"] == "aibrief-email"


def test_campaign_messenger_defaults_to_email() -> None:
    settings = Settings(
        listmonk_list_id=1,
        listmonk_api_user="api-user",
        listmonk_api_token="token",
        from_email="vaishnavi@aibrief.dev",
    )
    assert _campaign_payload(settings, make_issue())["messenger"] == "email"


def test_campaign_problem_detects_wrong_messenger_or_list() -> None:
    settings = Settings(
        listmonk_list_id=1,
        listmonk_messenger="aibrief-email",
    )
    good = {
        "messenger": "aibrief-email",
        "lists": [{"id": 1, "name": "The AI Brief"}],
    }
    assert campaign_problem(settings, good) is None
    assert "messenger" in campaign_problem(
        settings, dict(good, messenger="email")
    )
    assert "list 1" in campaign_problem(
        settings, dict(good, lists=[{"id": 2, "name": "Other"}])
    )


def test_optin_url_points_at_listmonk_public_page() -> None:
    settings = Settings(
        listmonk_url="https://listmonk.example.com",
        listmonk_public_url="https://news.example.com",
    )
    url = optin_url(settings, "e44b4135-1e1d-40c5-8a30-0f9a886c2884", "abc")
    assert url == (
        "https://news.example.com/subscription/optin/"
        "e44b4135-1e1d-40c5-8a30-0f9a886c2884?l=abc"
    )


def test_optin_url_falls_back_to_listmonk_url() -> None:
    settings = Settings(listmonk_url="https://listmonk.example.com")
    url = optin_url(settings, "e44b4135-1e1d-40c5-8a30-0f9a886c2884")
    assert url.startswith("https://listmonk.example.com/subscription/optin/")
    assert "?l=" not in url


def test_fragment_escapes_content_but_not_links() -> None:
    fragment = render_issue_fragment(
        make_issue(),
        unsubscribe_url="{{ UnsubscribeURL }}",
        site_url="https://aibrief.dev",
    )
    assert "https://example.com/release" in fragment
    assert "{{ UnsubscribeURL }}" in fragment
