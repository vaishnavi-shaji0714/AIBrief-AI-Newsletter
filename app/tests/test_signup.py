from __future__ import annotations

import logging

import pytest

import newsletter.signup as signup
from newsletter.config import Settings
from newsletter.listmonk_api import LookupUnavailable

SUB_UUID = "e44b4135-1e1d-40c5-8a30-0f9a886c2884"
LIST_UUID = "2e7e4b51-f31b-418a-a120-e41800cb689f"


class FakeResponse:
    def __init__(self, data, status: int = 200):
        self.status_code = status
        self.text = ""
        self._data = data

    def json(self):
        return {"data": self._data}


class FakeClient:
    response = FakeResponse({})

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, *args, **kwargs):
        return type(self).response


def settings(**overrides) -> Settings:
    values = {
        "listmonk_url": "https://listmonk.example.com",
        "listmonk_api_user": "api-user",
        "listmonk_api_token": "api-token",
        "listmonk_list_id": 1,
        "listmonk_public_url": "https://listmonk.example.com",
        "send_optin_via_app": True,
        "from_email": "vaishnavi@aibrief.dev",
        "from_name": "Vaishnavi Thekkekkara",
    }
    values.update(overrides)
    return Settings(**values)


def install(monkeypatch, *, configured: Settings, data, status: int = 200):
    FakeClient.response = FakeResponse(data, status)
    monkeypatch.setattr(signup.httpx, "Client", FakeClient)
    monkeypatch.setattr(signup, "get_settings", lambda: configured)
    events = []
    monkeypatch.setattr(
        signup,
        "_audit",
        lambda email, action, outcome, ip_hash=None: events.append(outcome),
    )
    return events


def test_app_sends_listmonk_optin_link_when_enabled(monkeypatch) -> None:
    configured = settings()
    events = install(
        monkeypatch,
        configured=configured,
        data={
            "uuid": SUB_UUID,
            "lists": [
                {
                    "id": 1,
                    "uuid": LIST_UUID,
                    "subscription_status": "unconfirmed",
                    "optin": "double",
                }
            ],
        },
    )
    calls = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    result = signup.subscribe("Reader@Example.com", "Reader")

    assert result["ok"] is True
    assert calls
    assert calls[0][1]["to_email"] == "reader@example.com"
    assert calls[0][1]["subscriber_uuid"] == SUB_UUID
    assert calls[0][1]["list_uuid"] == LIST_UUID
    assert "confirmation_email_sent" in events


def test_app_does_not_send_optin_when_disabled(monkeypatch) -> None:
    configured = settings(send_optin_via_app=False)
    install(
        monkeypatch,
        configured=configured,
        data={
            "uuid": SUB_UUID,
            "lists": [
                {
                    "id": 1,
                    "uuid": LIST_UUID,
                    "subscription_status": "unconfirmed",
                    "optin": "double",
                }
            ],
        },
    )
    calls = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: calls.append(args),
    )

    signup.subscribe("reader@example.com")

    assert calls == []


def test_app_skips_optin_when_already_confirmed(monkeypatch) -> None:
    configured = settings()
    install(
        monkeypatch,
        configured=configured,
        data={
            "uuid": SUB_UUID,
            "lists": [
                {
                    "id": 1,
                    "uuid": LIST_UUID,
                    "subscription_status": "confirmed",
                }
            ],
        },
    )
    calls = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: calls.append(args),
    )

    signup.subscribe("reader@example.com")

    assert calls == []


def test_optin_send_failure_is_reported_and_audited(monkeypatch) -> None:
    configured = settings()
    events = install(
        monkeypatch,
        configured=configured,
        data={
            "uuid": SUB_UUID,
            "lists": [
                {
                    "id": 1,
                    "uuid": LIST_UUID,
                    "subscription_status": "unconfirmed",
                    "optin": "double",
                }
            ],
        },
    )

    def fail(*args, **kwargs):
        raise RuntimeError("smtp down")

    monkeypatch.setattr(signup, "send_optin_confirmation", fail)

    with pytest.raises(signup.SignupUnavailable):
        signup.subscribe("reader@example.com")

    assert "confirmation_email_failed" in events


def test_optin_is_skipped_without_a_list_uuid(monkeypatch) -> None:
    configured = settings()
    existing = {
        "uuid": SUB_UUID,
        "lists": [{"id": 1, "subscription_status": "unconfirmed", "optin": "double"}],
    }
    install(
        monkeypatch,
        configured=configured,
        data=existing,
    )
    monkeypatch.setattr(signup, "subscriber", lambda email: existing)
    calls = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: calls.append(args),
    )

    signup.subscribe("reader@example.com")

    assert calls == []


def _existing_unconfirmed(monkeypatch) -> None:
    monkeypatch.setattr(
        signup,
        "subscriber",
        lambda email: {
            "uuid": SUB_UUID,
            "status": "enabled",
            "lists": [
                {
                    "id": 1,
                    "uuid": LIST_UUID,
                    "subscription_status": "unconfirmed",
                    "optin": "double",
                }
            ],
        },
    )


def test_resend_sends_confirmation_when_under_the_cap(monkeypatch) -> None:
    configured = settings()
    events = install(monkeypatch, configured=configured, data={}, status=409)
    _existing_unconfirmed(monkeypatch)
    monkeypatch.setattr(signup, "_confirmation_count", lambda email: 1)
    calls = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: calls.append(kwargs),
    )

    result = signup.subscribe("reader@example.com")

    assert result["outcome"] == "already_exists"
    assert calls and calls[0]["to_email"] == "reader@example.com"
    assert "confirmation_email_sent" in events


def test_resend_is_suppressed_after_the_daily_cap(monkeypatch) -> None:
    configured = settings()
    events = install(monkeypatch, configured=configured, data={}, status=409)
    _existing_unconfirmed(monkeypatch)
    monkeypatch.setattr(
        signup, "_confirmation_count", lambda email: signup.MAX_CONFIRMATIONS_PER_DAY
    )
    calls = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: calls.append(args),
    )

    result = signup.subscribe("reader@example.com")

    assert result["outcome"] == "already_exists"
    assert calls == []
    assert "confirmation_email_suppressed" in events


def test_subscriber_lookup_403_is_reported_and_redacted(monkeypatch, caplog) -> None:
    monkeypatch.setattr(signup, "get_settings", lambda: settings())
    monkeypatch.setattr(
        signup,
        "find_subscriber",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            LookupUnavailable("listmonk subscriber search failed (403)")
        ),
    )

    with caplog.at_level(logging.WARNING):
        with pytest.raises(signup.SignupUnavailable):
            signup.subscriber("reader@example.com")

    assert "403" in caplog.text
    assert "reader@example.com" not in caplog.text


def test_duplicate_signup_uses_lookup_and_resends_confirmation(monkeypatch) -> None:
    configured = settings()
    events = install(monkeypatch, configured=configured, data={}, status=409)
    monkeypatch.setattr(
        signup,
        "find_subscriber",
        lambda *args, **kwargs: {
            "uuid": SUB_UUID,
            "status": "enabled",
            "lists": [
                {
                    "id": 1,
                    "uuid": LIST_UUID,
                    "subscription_status": "unconfirmed",
                    "optin": "double",
                }
            ],
        },
    )
    monkeypatch.setattr(signup, "_confirmation_count", lambda email: 0)
    calls = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: calls.append(kwargs),
    )

    result = signup.subscribe("reader@example.com")

    assert result["outcome"] == "already_exists"
    assert calls and calls[0]["to_email"] == "reader@example.com"
    assert calls[0]["subscriber_uuid"] == SUB_UUID
    assert calls[0]["list_uuid"] == LIST_UUID
    assert "confirmation_email_sent" in events


def test_voluntary_resubscribe_requires_fresh_double_optin(monkeypatch) -> None:
    configured = settings()
    install(monkeypatch, configured=configured, data={}, status=409)
    current = {
        "id": 7,
        "uuid": SUB_UUID,
        "status": "disabled",
        "lists": [
            {
                "id": 1,
                "uuid": LIST_UUID,
                "optin": "double",
                "subscription_status": "confirmed",
            }
        ],
    }
    refreshed = {
        **current,
        "status": "enabled",
        "lists": [
            {
                "id": 1,
                "uuid": LIST_UUID,
                "optin": "double",
                "subscription_status": "unconfirmed",
            }
        ],
    }
    lookups = iter([current, refreshed])
    monkeypatch.setattr(signup, "subscriber", lambda email: next(lookups))
    monkeypatch.setattr(signup, "_confirmation_count", lambda email: 0)
    writes = []
    monkeypatch.setattr(
        signup,
        "_write_listmonk",
        lambda settings, method, path, payload, email: writes.append(
            (method, path, payload)
        ),
    )
    confirmations = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: confirmations.append(kwargs),
    )

    signup.subscribe("reader@example.com")

    assert writes == [
        (
            "put",
            "/api/subscribers/lists",
            {
                "ids": [7],
                "action": "add",
                "target_list_ids": [1],
                "status": "unconfirmed",
            },
        ),
        ("patch", "/api/subscribers/7", {"status": "enabled"}),
    ]
    assert confirmations and confirmations[0]["list_uuid"] == LIST_UUID


def test_blocklisted_subscriber_cannot_resubscribe_automatically(monkeypatch) -> None:
    install(monkeypatch, configured=settings(), data={}, status=409)
    monkeypatch.setattr(
        signup,
        "subscriber",
        lambda email: {
            "id": 7,
            "uuid": SUB_UUID,
            "status": "blocklisted",
            "lists": [
                {
                    "id": 1,
                    "uuid": LIST_UUID,
                    "optin": "double",
                    "subscription_status": "unsubscribed",
                }
            ],
        },
    )
    writes = []
    monkeypatch.setattr(
        signup,
        "_write_listmonk",
        lambda *args, **kwargs: writes.append(args),
    )
    confirmations = []
    monkeypatch.setattr(
        signup,
        "send_optin_confirmation",
        lambda *args, **kwargs: confirmations.append(args),
    )

    signup.subscribe("reader@example.com")

    assert writes == []
    assert confirmations == []


def test_website_unsubscribe_marks_native_list_membership(
    monkeypatch,
) -> None:
    configured = settings()
    monkeypatch.setattr(signup, "get_settings", lambda: configured)
    monkeypatch.setattr(
        signup,
        "subscriber",
        lambda email: {"id": 7, "status": "enabled"},
    )
    writes = []
    events = []
    monkeypatch.setattr(
        signup,
        "_write_listmonk",
        lambda settings, method, path, payload, email: writes.append(
            (method, path, payload)
        ),
    )
    monkeypatch.setattr(
        signup,
        "_audit",
        lambda email, action, outcome, ip_hash=None: events.append(outcome),
    )

    assert signup.unsubscribe("reader@example.com") is True

    assert writes == [
        (
            "put",
            "/api/subscribers/lists",
            {
                "ids": [7],
                "action": "unsubscribe",
                "target_list_ids": [1],
            },
        )
    ]
    assert events == ["list_unsubscribed"]
