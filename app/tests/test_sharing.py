"""Regression tests for responsive navigation and public social sharing.

These cover the guarantees that matter for a production launch:

* the mobile menu exposes every desktop destination and the sign-in control
  stays in the header,
* share links are built from the canonical public URL only, fully encoded,
* unpublished, private, local and subscriber-specific addresses are refused,
* the newsletter keeps the listmonk ``{{ UnsubscribeURL }}`` placeholder.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timezone
from urllib.parse import quote as urlquote

from fastapi.testclient import TestClient

import newsletter.public_site as site
import newsletter.review as review
from newsletter.auth import SESSION_COOKIE, create_session_token
from newsletter.config import Settings, get_settings
from newsletter.mailer import _campaign_payload, _text_body, render_issue_fragment
from newsletter.models import Issue
from newsletter.sharing import (
    GITHUB_REPOSITORY_URL,
    PUBLIC_ISSUE_STATUSES,
    home_url,
    is_public_url,
    public_issue_share_url,
    published_issue_url,
    share_links,
    story_permalink,
)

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


def make_issue(issue_date: date = date(2026, 12, 5)) -> Issue:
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
            "issue_date": issue_date,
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


def campaign_settings(**overrides) -> Settings:
    values = {
        "listmonk_list_id": 1,
        "listmonk_api_user": "api-user",
        "listmonk_api_token": "token",
        "listmonk_messenger": "aibrief-email",
        "from_email": "vaishnavi@aibrief.dev",
        "from_name": "Vaishnavi Thekkekkara",
        "site_url": "https://aibrief.dev",
    }
    values.update(overrides)
    return Settings(**values)


def app_client(monkeypatch) -> TestClient:
    monkeypatch.setattr(site, "_issue_rows", lambda limit, offset=0: [ROW][:limit])
    monkeypatch.setattr(site, "_issue_count", lambda: 1)
    monkeypatch.setattr(
        site,
        "_issue_by_date",
        lambda wanted: ROW if wanted == date(2026, 12, 3) else None,
    )
    monkeypatch.setattr(site, "_neighbours", lambda wanted: (None, None))
    monkeypatch.setattr(site, "search_issues", lambda query, limit=50: [ROW] if query else [])
    monkeypatch.setattr(review, "init_pool", lambda *args, **kwargs: None)
    monkeypatch.setattr(review, "start_scheduler", lambda: None)
    monkeypatch.setattr(review, "shutdown_scheduler", lambda: None)
    monkeypatch.setattr(review, "close_pools", lambda: None)
    return TestClient(review.app)


# --- URL construction -------------------------------------------------------


def test_share_links_are_fully_encoded_for_a_public_url() -> None:
    url = "https://aibrief.dev/archive/2026-12-03"
    encoded = urlquote(url, safe="")
    links = share_links(url, "A model ships & a tool changes")

    assert links["linkedin"] == (
        "https://www.linkedin.com/sharing/share-offsite/?url=" + encoded
    )
    assert links["x"].startswith("https://x.com/intent/post?text=")
    assert links["x"].endswith("&url=" + encoded)
    assert links["whatsapp"].startswith("https://wa.me/?text=")
    assert links["reddit"].endswith("&title=" + urlquote("A model ships & a tool changes", safe=""))
    assert links["email"].startswith("mailto:?subject=")
    assert encoded in links["email"]
    # Every value is percent-encoded: no raw spaces or ampersands.
    for value in links.values():
        assert " " not in value


def test_share_links_refuse_non_public_targets() -> None:
    refused = [
        "",
        "http://localhost:8000/archive/2026-12-03",
        "http://127.0.0.1/archive/2026-12-03",
        "https://localhost/archive/2026-12-03",
        "https://aibrief.dev/review/abc",
        "https://aibrief.dev/login",
        "https://aibrief.dev/account",
        "https://aibrief.dev/mcp/",
        "https://aibrief.dev/api/signup",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ]
    for target in refused:
        assert not is_public_url(target), target
        assert share_links(target, "Subject") == {}, target


def test_share_links_refuse_private_networks_and_embedded_credentials() -> None:
    refused = [
        "http://10.0.0.5/archive/2026-12-03",
        "http://192.168.1.20/archive/2026-12-03",
        "http://172.16.4.4/archive/2026-12-03",
        "http://169.254.10.1/archive/2026-12-03",
        "http://[::1]/archive/2026-12-03",
        "http://[fd00::1]/archive/2026-12-03",
        "https://aibrief.dev.local/archive/2026-12-03",
        # A token in the userinfo section would be echoed into the share link.
        "https://secret-token@aibrief.dev/archive/2026-12-03",
    ]
    for target in refused:
        assert not is_public_url(target), target
        assert share_links(target, "Subject") == {}, target


def test_share_links_refuse_token_and_subscriber_query_parameters() -> None:
    refused = [
        # Session / auth tokens.
        "https://aibrief.dev/archive/2026-12-03?token=abc123",
        "https://aibrief.dev/archive/2026-12-03?access_token=abc123",
        "https://aibrief.dev/archive/2026-12-03?sessionid=abc123",
        # Listmonk-style subscriber identity and personalised unsubscribe.
        "https://aibrief.dev/subscription?e=reader%40example.com&s=abc",
        "https://aibrief.dev/archive/2026-12-03?email=reader%40example.com",
        "https://aibrief.dev/archive/2026-12-03?subscriber_uuid=0000-1111",
        "https://aibrief.dev/archive/2026-12-03?u=" + "a" * 40,
    ]
    for target in refused:
        assert not is_public_url(target), target
        assert share_links(target, "Subject") == {}, target


def test_share_links_accept_a_clean_public_url_with_harmless_parameters() -> None:
    assert is_public_url("https://aibrief.dev/archive/2026-12-03")
    assert is_public_url("https://aibrief.dev/archive/2026-12-03?ref=newsletter")
    assert share_links("https://aibrief.dev/archive/2026-12-03?ref=x", "T")["x"]


def test_story_permalink_uses_the_public_anchor() -> None:
    canonical = "https://aibrief.dev/archive/2026-12-03"
    assert story_permalink(canonical, "story-one") == canonical + "#story-one"
    # Bad or missing anchors fall back to the issue URL rather than a broken link.
    assert story_permalink(canonical, "") == canonical
    assert story_permalink(canonical, "bad id/with slash") == canonical


def test_url_helpers() -> None:
    assert published_issue_url("https://aibrief.dev/", "2026-12-03") == (
        "https://aibrief.dev/archive/2026-12-03"
    )
    assert home_url("https://aibrief.dev") == "https://aibrief.dev/"
    assert is_public_url(home_url("https://aibrief.dev"))


# --- Newsletter HTML --------------------------------------------------------


def test_fragment_has_share_section_and_keeps_unsubscribe_placeholder() -> None:
    fragment = render_issue_fragment(
        make_issue(),
        unsubscribe_url="{{ UnsubscribeURL }}",
        site_url="https://aibrief.dev",
        share_url="https://aibrief.dev/archive/2026-12-05",
    )
    assert "Enjoyed today" in fragment
    assert "Share The AI Brief with your network" in fragment
    assert "Read Online" in fragment
    assert GITHUB_REPOSITORY_URL in fragment
    assert "{{ UnsubscribeURL }}" in fragment
    canonical = "https://aibrief.dev/archive/2026-12-05"
    assert urlquote(canonical, safe="") in fragment
    # Story permalinks, not the raw source, for story-level sharing.
    assert urlquote(canonical + "#model-release", safe="") in fragment
    # No private address anywhere in the rendered email.
    for private in ("/review", "/login", "/account", "localhost", "127.0.0.1"):
        assert private not in fragment


def test_fragment_falls_back_to_homepage_when_issue_is_unpublished() -> None:
    for share_url in (None, "", "http://localhost:8000/archive/2026-12-05"):
        fragment = render_issue_fragment(
            make_issue(),
            unsubscribe_url="{{ UnsubscribeURL }}",
            site_url="https://aibrief.dev",
            share_url=share_url,
        )
        assert "Read Online" in fragment
        assert urlquote("https://aibrief.dev/", safe="") in fragment
        assert "localhost" not in fragment
        assert "{{ UnsubscribeURL }}" in fragment


def test_plain_text_body_has_share_links_and_placeholder() -> None:
    body = _text_body(
        make_issue(),
        "{{ UnsubscribeURL }}",
        share_url="https://aibrief.dev/archive/2026-12-05",
        site_url="https://aibrief.dev",
    )
    assert "Enjoyed today's briefing?" in body
    assert "LinkedIn: https://www.linkedin.com/sharing/share-offsite/?url=" in body
    assert "Read online: https://aibrief.dev/archive/2026-12-05" in body
    assert f"GitHub: {GITHUB_REPOSITORY_URL}" in body
    assert "Unsubscribe: {{ UnsubscribeURL }}" in body
    assert "localhost" not in body


def test_plain_text_body_falls_back_to_homepage() -> None:
    body = _text_body(
        make_issue(),
        "{{ UnsubscribeURL }}",
        site_url="https://aibrief.dev",
    )
    assert "Read online: https://aibrief.dev/" in body
    assert "archive/" not in body


def test_send_smtp_shares_the_homepage_for_test_mail() -> None:
    """Test mail is a rehearsal: it must never link an issue-specific URL."""
    import newsletter.mailer as mailer

    sent: list = []

    class FakeSmtp:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def starttls(self, **kwargs) -> None:
            pass

        def login(self, *args, **kwargs) -> None:
            pass

        def send_message(self, message) -> None:
            sent.append(message)

        def quit(self) -> None:
            pass

    original = mailer.smtplib.SMTP
    mailer.smtplib.SMTP = FakeSmtp
    try:
        settings = campaign_settings(
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_username="",
            smtp_password="",
            owner_email="owner@aibrief.dev",
        )
        mailer.send_smtp(
            settings,
            make_issue(date(2026, 12, 5)),
            to_email="owner@aibrief.dev",
            kind="test",
            share_status="sent",
        )
    finally:
        mailer.smtplib.SMTP = original

    message = sent[0]
    html_body = message.get_body(preferencelist=("html",)).get_content()
    text_body = message.get_body(preferencelist=("plain",)).get_content()
    assert "archive/2026-12-05" not in html_body
    assert "archive/2026-12-05" not in text_body
    assert urlquote("https://aibrief.dev/", safe="") in html_body


def test_send_smtp_practice_uses_canonical_only_for_a_public_issue() -> None:
    import newsletter.mailer as mailer

    sent: list = []

    class FakeSmtp:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def starttls(self, **kwargs) -> None:
            pass

        def login(self, *args, **kwargs) -> None:
            pass

        def send_message(self, message) -> None:
            sent.append(message)

        def quit(self) -> None:
            pass

    original = mailer.smtplib.SMTP
    mailer.smtplib.SMTP = FakeSmtp
    try:
        settings = campaign_settings(
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_username="",
            smtp_password="",
            owner_email="owner@aibrief.dev",
        )
        mailer.send_smtp(
            settings,
            make_issue(date(2026, 12, 5)),
            to_email="owner@aibrief.dev",
            kind="practice",
            share_status="approved",
        )
        mailer.send_smtp(
            settings,
            make_issue(date(2026, 12, 5)),
            to_email="owner@aibrief.dev",
            kind="practice",
            share_status="draft",
        )
    finally:
        mailer.smtplib.SMTP = original

    approved_html = sent[0].get_body(preferencelist=("html",)).get_content()
    draft_html = sent[1].get_body(preferencelist=("html",)).get_content()
    canonical = urlquote("https://aibrief.dev/archive/2026-12-05", safe="")
    homepage = urlquote("https://aibrief.dev/", safe="")

    assert canonical in approved_html
    assert "archive/2026-12-05" not in draft_html
    assert homepage in draft_html


def test_email_html_needs_no_javascript() -> None:
    """Share links in mail must be plain anchors: no scripts, no handlers."""
    fragment = render_issue_fragment(
        make_issue(date(2026, 12, 5)),
        unsubscribe_url="{{ UnsubscribeURL }}",
        site_url="https://aibrief.dev",
        share_url="https://aibrief.dev/archive/2026-12-05",
    )
    lowered = fragment.lower()
    assert "<script" not in lowered
    assert "javascript:" not in lowered
    assert "onclick" not in lowered
    assert "<button" not in lowered
    # Every sharing network is a real href, so it works in a mail client.
    for network in ("linkedin.com", "x.com", "wa.me", "reddit.com", "mailto:"):
        assert 'href="' in fragment and network in fragment


def test_plain_text_alternative_has_absolute_links() -> None:
    body = _text_body(
        make_issue(date(2026, 12, 5)),
        "{{ UnsubscribeURL }}",
        share_url="https://aibrief.dev/archive/2026-12-05",
        site_url="https://aibrief.dev",
    )
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith(("LinkedIn:", "X:", "WhatsApp:", "Email:", "Reddit:")):
            assert "https://" in stripped or "mailto:" in stripped
    assert "Read online: https://aibrief.dev/archive/2026-12-05" in body


def test_campaign_payload_shares_the_canonical_issue_url() -> None:
    settings = campaign_settings()
    payload = _campaign_payload(
        settings, make_issue(date(2026, 12, 5)), status="approved"
    )
    canonical = "https://aibrief.dev/archive/2026-12-05"
    assert urlquote(canonical, safe="") in payload["body"]
    assert urlquote(canonical, safe="") in payload["altbody"]
    assert "{{ UnsubscribeURL }}" in payload["body"]
    assert "{{ UnsubscribeURL }}" in payload["altbody"]


def test_campaign_payload_uses_homepage_for_a_future_issue() -> None:
    settings = campaign_settings()
    payload = _campaign_payload(
        settings, make_issue(date(2099, 1, 1)), status="approved"
    )
    assert "archive/2099-01-01" not in payload["body"]
    assert urlquote("https://aibrief.dev/", safe="") in payload["body"]
    assert "{{ UnsubscribeURL }}" in payload["body"]


def test_campaign_payload_uses_homepage_for_an_unpublished_issue() -> None:
    """A date check alone is not proof of publication: a draft is a 404."""
    settings = campaign_settings()
    for status in (None, "", "draft", "discarded", "skipped", "failed", "partial"):
        payload = _campaign_payload(
            settings, make_issue(date(2026, 12, 5)), status=status
        )
        assert "archive/2026-12-05" not in payload["body"], status
        assert "archive/2026-12-05" not in payload["altbody"], status
        assert urlquote("https://aibrief.dev/", safe="") in payload["body"]
        assert "{{ UnsubscribeURL }}" in payload["body"]


def test_campaign_payload_shares_the_canonical_url_for_every_public_status() -> None:
    settings = campaign_settings()
    for status in ("approved", "sending", "sent"):
        payload = _campaign_payload(
            settings, make_issue(date(2026, 12, 5)), status=status
        )
        assert (
            urlquote("https://aibrief.dev/archive/2026-12-05", safe="")
            in payload["body"]
        ), status


def test_public_issue_share_url_matches_the_publication_rule() -> None:
    site = "https://aibrief.dev/"
    today = date(2026, 12, 10)

    assert (
        public_issue_share_url(site, date(2026, 12, 5), "sent", today=today)
        == "https://aibrief.dev/archive/2026-12-05"
    )
    # Future dates are not served yet, whatever the status.
    assert public_issue_share_url(site, date(2026, 12, 11), "sent", today=today) is None
    # Unpublished statuses never get a canonical link.
    for status in (None, "", "draft", "discarded", "skipped", "failed", "partial"):
        assert public_issue_share_url(site, date(2026, 12, 5), status, today=today) is None
    # The published-status set matches the public site's SQL filter.
    assert PUBLIC_ISSUE_STATUSES == {"approved", "sending", "sent"}


def test_public_status_sql_tracks_the_shared_constant() -> None:
    for status in PUBLIC_ISSUE_STATUSES:
        assert f"'{status}'" in site._PUBLIC_STATUS_SQL
    assert "draft" not in site._PUBLIC_STATUS_SQL
    assert "discarded" not in site._PUBLIC_STATUS_SQL


# --- Website ---------------------------------------------------------------


def _share_hrefs(page: str) -> list[str]:
    return re.findall(
        r'href="(https://www\.linkedin\.com/[^"]+|https://x\.com/[^"]+|'
        r'https://wa\.me/[^"]+|https://www\.reddit\.com/[^"]+|mailto:[^"]+)"',
        page,
    )


def test_issue_page_renders_public_share_links(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "site_url", "https://aibrief.dev")
    canonical = "https://aibrief.dev/archive/2026-12-03"

    with app_client(monkeypatch) as client:
        page = client.get("/archive/2026-12-03").text

    hrefs = _share_hrefs(page)
    assert len(hrefs) >= 5, "newsletter-level share links missing"
    assert urlquote(canonical, safe="") in page
    # Story-level share links use the public anchor.
    assert urlquote(canonical + "#story-one", safe="") in page
    encoded_canonical = urlquote(canonical, safe="")
    encoded_story = urlquote(canonical + "#story-one", safe="")
    for href in hrefs:
        assert encoded_canonical in href or encoded_story in href
        assert "localhost" not in href
        assert "/review" not in href
        assert "/account" not in href
    assert GITHUB_REPOSITORY_URL in page
    # Copy-link and native share stay available as progressive enhancement.
    assert 'data-share="copy"' in page
    assert 'data-share="native"' in page


def test_issue_page_metadata_is_issue_specific(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "site_url", "https://aibrief.dev")

    with app_client(monkeypatch) as client:
        page = client.get("/archive/2026-12-03").text

    assert '<link rel="canonical" href="https://aibrief.dev/archive/2026-12-03">' in page
    assert '<meta property="og:type" content="article">' in page
    assert '<meta property="og:url" content="https://aibrief.dev/archive/2026-12-03">' in page
    assert '<meta name="twitter:title"' in page
    assert '<meta name="twitter:url" content="https://aibrief.dev/archive/2026-12-03">' in page
    assert '<meta property="article:published_time" content="2026-12-03T00:00:00+00:00">' in page
    # Drafts are never reachable here: only published issues are served.
    assert "localhost" not in page


def test_header_sign_in_and_mobile_navigation(monkeypatch) -> None:
    with app_client(monkeypatch) as client:
        page = client.get("/").text

    # Sign in stays in the header without opening the menu.
    assert '<a class="nav-signin" href="/login">Sign in</a>' in page
    # Every desktop destination is in the collapsed menu too.
    for path in ("/latest", "/archive", "/about", "/how", "/search", "/#subscribe"):
        assert f'href="{path}"' in page, path
    # The menu itself.
    assert 'id="site-nav"' in page
    assert 'data-nav-toggle' in page
    assert 'aria-controls="site-nav"' in page
    assert 'aria-expanded="false"' in page
    # The repository link is a plain project link, not a share endpoint, and
    # is labelled as "View on GitHub" rather than offered as a share target.
    assert f'href="{GITHUB_REPOSITORY_URL}"' in page
    assert ">View on GitHub</a>" in page
    assert "share-button" not in page.split(GITHUB_REPOSITORY_URL)[0].rsplit("<a", 1)[-1]
    # Without JavaScript the links stay visible; the flag is set before paint.
    assert "classList.add('has-js')" in page


def test_header_offers_account_instead_of_sign_in_when_signed_in(
    monkeypatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "session_secret", "test-session-secret")
    token = create_session_token(
        "reader@example.com",
        settings.session_secret,
        settings.session_ttl_days,
    )

    with app_client(monkeypatch) as client:
        client.cookies.set(SESSION_COOKIE, token)
        page = client.get("/").text

    assert '<a class="nav-signin" href="/account">Account</a>' in page
    assert '<a class="nav-signin" href="/login">Sign in</a>' not in page


def test_home_page_has_no_private_share_targets(monkeypatch) -> None:
    with app_client(monkeypatch) as client:
        page = client.get("/").text

    for href in _share_hrefs(page):
        assert "localhost" not in href
        assert "/review" not in href


def test_html_is_not_shared_cached_with_a_signed_in_header(monkeypatch) -> None:
    """A cached signed-in render must never reach another reader."""
    settings = get_settings()
    monkeypatch.setattr(settings, "session_secret", "test-session-secret")
    token = create_session_token(
        "reader@example.com",
        settings.session_secret,
        settings.session_ttl_days,
    )

    with app_client(monkeypatch) as client:
        anonymous = client.get("/")
        client.cookies.set(SESSION_COOKIE, token)
        signed_in = client.get("/")

    for response in (anonymous, signed_in):
        assert "cookie" in response.headers["vary"].lower()
        cache_control = response.headers["cache-control"].lower()
        assert "private" in cache_control
        assert "no-cache" in cache_control

    # Feeds are identical for every reader and stay cacheable.
    with app_client(monkeypatch) as client:
        feed = client.get("/rss.xml")
    assert "private" not in feed.headers.get("cache-control", "").lower()


def test_source_article_links_keep_their_query_string() -> None:
    """Hardening share targets must not strip legitimate source attribution."""
    source = "https://example.com/release?utm_source=aibrief&ref=issue-2026-12-05"
    issue = make_issue(date(2026, 12, 5))
    issue = issue.model_copy(
        update={
            "stories": [
                issue.stories[0].model_copy(update={"source_url": source}),
                issue.stories[1],
                issue.stories[2],
            ]
        }
    )
    fragment = render_issue_fragment(
        issue,
        unsubscribe_url="{{ UnsubscribeURL }}",
        site_url="https://aibrief.dev",
        share_url="https://aibrief.dev/archive/2026-12-05",
    )
    assert html.escape(source, quote=True) in fragment


def test_mobile_navigation_styles_work_without_javascript() -> None:
    from pathlib import Path

    import newsletter

    css = (
        Path(newsletter.__file__).parent / "static" / "public.css"
    ).read_text(encoding="utf-8")
    # The collapsed drawer is opt-in via .has-js; the baseline stays visible.
    assert ".has-js .site-nav" in css
    assert ".has-js .nav-toggle" in css
    assert "flex-basis: 100%" in css
