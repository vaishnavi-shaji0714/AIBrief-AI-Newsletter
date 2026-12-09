from __future__ import annotations

import base64
import logging
import smtplib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import newsletter.messenger as messenger
from newsletter.config import Settings
from newsletter.listmonk_api import LookupUnavailable

CAMP_UUID = "2e7e4b51-f31b-418a-a120-e41800cb689f"
SUB_UUID = "e44b4135-1e1d-40c5-8a30-0f9a886c2884"
SECOND_UUID = "11111111-1111-4111-8111-111111111111"


def settings(**overrides) -> Settings:
    values = {
        "messenger_username": "listmonk",
        "messenger_password": "messenger-secret",
        "from_name": "Vaishnavi Thekkekkara",
        "from_email": "vaishnavi@aibrief.dev",
        "listmonk_url": "https://listmonk.example.com",
        "listmonk_api_user": "api-user",
        "listmonk_api_token": "api-token",
        "listmonk_list_id": 1,
        "listmonk_messenger": "aibrief-email",
        "smtp_host": "smtp.gmail.com",
        "smtp_username": "owner@gmail.com",
        "smtp_password": "app-password",
    }
    values.update(overrides)
    return Settings(**values)


def auth(value: str = "listmonk:messenger-secret") -> dict[str, str]:
    return {
        "Authorization": "Basic "
        + base64.b64encode(value.encode("utf-8")).decode("ascii")
    }


def payload(**overrides) -> dict:
    # Mirrors the JSON shape listmonk v6.2.0's postback messenger actually
    # sends: no attachments is null, an untagged campaign is null, and the
    # campaign carries its headers array.
    data = {
        "subject": "A smaller model ships at a lower price",
        "from_email": "Vaishnavi Thekkekkara <vaishnavi@aibrief.dev>",
        "content_type": "html",
        "body": (
            '<p>Hello <a href="https://aibrief.dev/unsubscribe/abc">'
            "unsubscribe</a></p>"
        ),
        "recipients": [
            {
                "uuid": SUB_UUID,
                "email": "reader@example.com",
                "name": "Reader",
                "attribs": {"phone": "123"},
                "status": "enabled",
            }
        ],
        "campaign": {
            "from_email": "Vaishnavi Thekkekkara <vaishnavi@aibrief.dev>",
            "uuid": CAMP_UUID,
            "name": "AI Brief 2026-12-09",
            "headers": [{"X-AIBrief-Test": "synthetic"}],
            "tags": ["ai-brief", "2026-12-09"],
        },
        "attachments": None,
    }
    data.update(overrides)
    return data


def client(monkeypatch, configured: Settings | None = None) -> TestClient:
    configured = configured or settings()
    monkeypatch.setattr(messenger, "get_settings", lambda: configured)
    app = FastAPI()
    app.include_router(messenger.router)
    return TestClient(app)


def install_delivery(
    monkeypatch,
    *,
    claim: messenger.Claim | None = None,
    smtp_error: Exception | None = None,
    verify_error: Exception | None = None,
):
    sent = []
    failed = []

    def fake_claim(*args):
        return claim or messenger.Claim(True)

    def fake_verify(settings_obj, recipient):
        if verify_error:
            raise verify_error

    def fake_smtp(settings_obj, message, timeout=15):
        if smtp_error:
            raise smtp_error
        sent.append(message)

    monkeypatch.setattr(messenger, "claim_send", fake_claim)
    monkeypatch.setattr(messenger, "_verify_recipient", fake_verify)
    monkeypatch.setattr(messenger, "_smtp_send", fake_smtp)
    monkeypatch.setattr(messenger, "mark_sent", lambda *args: None)
    monkeypatch.setattr(
        messenger, "mark_failed", lambda *args: failed.append(args)
    )
    monkeypatch.setattr(messenger, "mark_skipped", lambda *args: None)
    return sent, failed


def test_missing_auth_is_rejected(monkeypatch) -> None:
    http = client(monkeypatch)
    response = http.post("/api/messenger", json=payload())
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Basic"


def test_wrong_auth_is_rejected(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)
    response = http.post(
        "/api/messenger", json=payload(), headers=auth("listmonk:wrong")
    )
    assert response.status_code == 401
    assert sent == []


def test_unconfigured_messenger_returns_503(monkeypatch) -> None:
    http = client(monkeypatch, settings(messenger_password=""))
    response = http.post("/api/messenger", json=payload(), headers=auth())
    assert response.status_code == 503


def test_html_delivery_uses_configured_sender_and_keeps_body(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)

    response = http.post(
        "/api/messenger", json=payload(), headers=auth()
    )

    assert response.status_code == 200
    assert response.json()["sent"] == 1
    assert len(sent) == 1
    message = sent[0]
    assert message["To"] == "reader@example.com"
    assert "vaishnavi@aibrief.dev" in message["From"]
    assert message.get_content_subtype() == "html"
    assert (
        "https://aibrief.dev/unsubscribe/abc"
        in message.get_content()
    )


def test_plain_delivery(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)
    body = "Plain text body\n\nUnsubscribe: https://aibrief.dev/subscription"

    response = http.post(
        "/api/messenger",
        json=payload(content_type="plain", body=body),
        headers=auth(),
    )

    assert response.status_code == 200
    assert sent[0].get_content_subtype() == "plain"
    assert sent[0].get_content().strip() == body


def test_sender_override_is_rejected(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)

    response = http.post(
        "/api/messenger",
        json=payload(from_email="Attacker <evil@example.com>"),
        headers=auth(),
    )

    assert response.status_code == 422
    assert sent == []


@pytest.mark.parametrize(
    "placeholder",
    ["{{ UnsubscribeURL }}", "{{ $UnsubscribeURL . }}"],
)
def test_unrendered_unsubscribe_link_is_rejected(monkeypatch, placeholder) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)

    response = http.post(
        "/api/messenger",
        json=payload(body=f"<p>Hello {placeholder}</p>"),
        headers=auth(),
    )

    assert response.status_code == 422
    assert sent == []


def test_ineligible_recipient_status_is_rejected(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)
    recipient = dict(payload()["recipients"][0], status="unconfirmed")

    response = http.post(
        "/api/messenger",
        json=payload(recipients=[recipient]),
        headers=auth(),
    )

    assert response.status_code == 422
    assert sent == []


def test_disabled_listmonk_status_is_accepted_and_skipped(monkeypatch) -> None:
    sent, failed = install_delivery(monkeypatch)
    skipped = []
    monkeypatch.setattr(
        messenger, "mark_skipped", lambda *args: skipped.append(args)
    )
    http = client(monkeypatch)
    recipient = dict(payload()["recipients"][0], status="disabled")

    response = http.post(
        "/api/messenger",
        json=payload(recipients=[recipient]),
        headers=auth(),
    )

    assert response.status_code == 200
    assert response.json()["sent"] == 0
    assert response.json()["skipped"] == 1
    assert sent == []
    assert failed == []
    assert skipped and "not enabled" in skipped[0][2]


def test_invalid_recipient_email_is_rejected(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)
    recipient = dict(payload()["recipients"][0], email="not-an-email")

    response = http.post(
        "/api/messenger",
        json=payload(recipients=[recipient]),
        headers=auth(),
    )

    assert response.status_code == 422
    assert sent == []


def test_unsupported_content_type_is_rejected(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)

    response = http.post(
        "/api/messenger",
        json=payload(content_type="sms"),
        headers=auth(),
    )

    assert response.status_code == 422
    assert sent == []


def test_v620_null_attachments_is_accepted(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)

    response = http.post(
        "/api/messenger",
        json=payload(attachments=None),
        headers=auth(),
    )

    assert response.status_code == 200
    assert len(sent) == 1


def test_v620_null_tags_and_attribs_are_accepted(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)
    data = payload()
    data["campaign"]["tags"] = None
    data["recipients"][0]["attribs"] = None

    response = http.post("/api/messenger", json=data, headers=auth())

    assert response.status_code == 200
    assert len(sent) == 1
    assert sent[0].get_content_subtype() == "html"


@pytest.mark.parametrize("content_type", ["richtext", "markdown", "visual"])
def test_rendered_non_plain_content_types_are_delivered_as_html(
    monkeypatch, content_type
) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)

    response = http.post(
        "/api/messenger",
        json=payload(content_type=content_type),
        headers=auth(),
    )

    assert response.status_code == 200
    assert sent[0].get_content_subtype() == "html"


def test_validation_failure_logs_only_sanitized_fields_and_correlation_id(
    monkeypatch, caplog
) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)

    with caplog.at_level(logging.WARNING):
        response = http.post(
            "/api/messenger",
            json=payload(content_type="sms"),
            headers=auth(),
        )

    assert response.status_code == 422
    body = response.json()
    assert body["correlation_id"]
    assert "content_type" in caplog.text
    assert "value_error" in caplog.text
    # No body, address, attributes, or auth material in diagnostics.
    assert "reader@example.com" not in caplog.text
    assert "unsubscribe/abc" not in caplog.text
    assert "phone" not in caplog.text
    assert "messenger-secret" not in caplog.text


def test_missing_campaign_is_rejected(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)
    data = payload()
    del data["campaign"]

    response = http.post("/api/messenger", json=data, headers=auth())

    assert response.status_code == 422
    assert sent == []


def test_too_many_recipients_are_rejected(monkeypatch) -> None:
    sent, _ = install_delivery(monkeypatch)
    http = client(monkeypatch)
    base = payload()["recipients"][0]
    recipients = [
        dict(base, uuid=f"00000000-0000-4000-8000-{index:012d}")
        for index in range(messenger.MAX_RECIPIENTS + 1)
    ]

    response = http.post(
        "/api/messenger", json=payload(recipients=recipients), headers=auth()
    )

    assert response.status_code == 422
    assert sent == []


def test_duplicate_delivery_is_idempotent(monkeypatch) -> None:
    sent, _ = install_delivery(
        monkeypatch, claim=messenger.Claim(False, duplicate=True)
    )
    http = client(monkeypatch)

    response = http.post("/api/messenger", json=payload(), headers=auth())

    assert response.status_code == 200
    assert response.json()["duplicates"] == 1
    assert sent == []


def test_in_progress_delivery_returns_409(monkeypatch) -> None:
    sent, _ = install_delivery(
        monkeypatch, claim=messenger.Claim(False, reason="in progress")
    )
    http = client(monkeypatch)

    response = http.post("/api/messenger", json=payload(), headers=auth())

    assert response.status_code == 409
    assert sent == []


def test_smtp_failure_returns_502_and_redacts_address(
    monkeypatch, caplog
) -> None:
    sent, failed = install_delivery(
        monkeypatch,
        smtp_error=smtplib.SMTPException("550 reader@example.com rejected"),
    )
    http = client(monkeypatch)

    with caplog.at_level(logging.WARNING):
        response = http.post("/api/messenger", json=payload(), headers=auth())

    assert response.status_code == 502
    assert sent == []
    assert failed
    assert "reader@example.com" not in failed[0][2]
    assert "reader@example.com" not in caplog.text


def test_recipient_verification_failure_rejects_before_smtp(monkeypatch) -> None:
    sent, failed = install_delivery(
        monkeypatch, verify_error=messenger.MessengerRejected("not confirmed")
    )
    http = client(monkeypatch)

    response = http.post("/api/messenger", json=payload(), headers=auth())

    assert response.status_code == 403
    assert sent == []
    assert failed


def test_partial_failure_sends_the_valid_recipient_once(monkeypatch) -> None:
    first = dict(payload()["recipients"][0])
    second = dict(first, uuid=SECOND_UUID, email="second@example.com")

    sent = []
    failed = []

    monkeypatch.setattr(
        messenger, "claim_send", lambda *args: messenger.Claim(True)
    )
    monkeypatch.setattr(messenger, "_verify_recipient", lambda *args: None)
    monkeypatch.setattr(messenger, "mark_sent", lambda *args: None)
    monkeypatch.setattr(
        messenger, "mark_failed", lambda *args: failed.append(args)
    )

    def fake_smtp(settings_obj, message, timeout=15):
        if message["To"] == "second@example.com":
            raise smtplib.SMTPException("temporary failure")
        sent.append(message)

    monkeypatch.setattr(messenger, "_smtp_send", fake_smtp)
    http = client(monkeypatch)

    response = http.post(
        "/api/messenger",
        json=payload(recipients=[first, second]),
        headers=auth(),
    )

    assert response.status_code == 502
    assert len(sent) == 1
    assert sent[0]["To"] == "reader@example.com"
    assert failed


def test_auth_header_is_never_logged(monkeypatch, caplog) -> None:
    install_delivery(monkeypatch)
    http = client(monkeypatch)
    header = "listmonk:messenger-secret"

    with caplog.at_level(logging.INFO):
        http.post("/api/messenger", json=payload(), headers=auth(header))

    assert "messenger-secret" not in caplog.text
    assert base64.b64encode(header.encode()).decode() not in caplog.text


def verified_row(**overrides) -> dict:
    data = {
        "id": 7,
        "uuid": SUB_UUID,
        "email": "reader@example.com",
        "status": "enabled",
        "lists": [{"id": 1, "subscription_status": "confirmed"}],
    }
    data.update(overrides)
    return data


def recipient() -> messenger.Recipient:
    return messenger.Recipient(**payload()["recipients"][0])


def test_recipient_verification_uses_exact_search_lookup(monkeypatch) -> None:
    calls = []

    def fake_lookup(settings_obj, email, *, fresh=False):
        calls.append((email, fresh))
        return verified_row()

    monkeypatch.setattr(messenger, "find_subscriber", fake_lookup)

    messenger._verify_recipient(settings(), recipient())

    assert calls == [("reader@example.com", True)]


def test_recipient_verification_rejects_a_different_uuid(monkeypatch) -> None:
    monkeypatch.setattr(
        messenger,
        "find_subscriber",
        lambda *args, **kwargs: verified_row(uuid=SECOND_UUID),
    )

    with pytest.raises(messenger.MessengerRejected):
        messenger._verify_recipient(settings(), recipient())


def test_recipient_verification_rejects_a_different_email(monkeypatch) -> None:
    monkeypatch.setattr(
        messenger,
        "find_subscriber",
        lambda *args, **kwargs: verified_row(email="other@example.com"),
    )

    with pytest.raises(messenger.MessengerRejected):
        messenger._verify_recipient(settings(), recipient())


def test_recipient_verification_rejects_unconfirmed_membership(monkeypatch) -> None:
    monkeypatch.setattr(
        messenger,
        "find_subscriber",
        lambda *args, **kwargs: verified_row(
            lists=[{"id": 1, "subscription_status": "unconfirmed"}]
        ),
    )

    with pytest.raises(messenger.MessengerSkipped):
        messenger._verify_recipient(settings(), recipient())


def test_recipient_verification_skips_unsubscribed_membership(monkeypatch) -> None:
    monkeypatch.setattr(
        messenger,
        "find_subscriber",
        lambda *args, **kwargs: verified_row(
            lists=[{"id": 1, "subscription_status": "unsubscribed"}]
        ),
    )

    with pytest.raises(messenger.MessengerSkipped):
        messenger._verify_recipient(settings(), recipient())


def test_recipient_verification_skips_disabled_subscriber(monkeypatch) -> None:
    monkeypatch.setattr(
        messenger,
        "find_subscriber",
        lambda *args, **kwargs: verified_row(status="disabled"),
    )

    with pytest.raises(messenger.MessengerSkipped):
        messenger._verify_recipient(settings(), recipient())


def test_recipient_verification_403_is_unavailable_and_redacted(
    monkeypatch, caplog
) -> None:
    monkeypatch.setattr(
        messenger,
        "find_subscriber",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            LookupUnavailable("listmonk subscriber search failed (403)")
        ),
    )

    with caplog.at_level(logging.WARNING):
        with pytest.raises(messenger.MessengerUnavailable):
            messenger._verify_recipient(settings(), recipient())

    assert "403" in caplog.text
    assert "reader@example.com" not in caplog.text


def test_lookup_403_returns_503_and_does_not_call_smtp(monkeypatch) -> None:
    sent, failed = [], []
    monkeypatch.setattr(messenger, "claim_send", lambda *args: messenger.Claim(True))
    monkeypatch.setattr(messenger, "mark_sent", lambda *args: None)
    monkeypatch.setattr(messenger, "mark_failed", lambda *args: failed.append(args))
    monkeypatch.setattr(
        messenger,
        "find_subscriber",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            LookupUnavailable("listmonk subscriber search failed (403)")
        ),
    )
    monkeypatch.setattr(
        messenger, "_smtp_send", lambda *args, **kwargs: sent.append(args)
    )
    http = client(monkeypatch)

    response = http.post("/api/messenger", json=payload(), headers=auth())

    assert response.status_code == 503
    assert sent == []
    assert failed
