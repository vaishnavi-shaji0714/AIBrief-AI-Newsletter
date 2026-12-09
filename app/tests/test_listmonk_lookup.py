from __future__ import annotations

import logging

import pytest

import newsletter.listmonk_api as lookup
from newsletter.config import Settings

SUB_UUID = "e44b4135-1e1d-40c5-8a30-0f9a886c2884"


def settings(**overrides) -> Settings:
    values = {
        "listmonk_url": "https://listmonk.example.com",
        "listmonk_api_user": "api-user",
        "listmonk_api_token": "api-token",
        "listmonk_list_id": 3,
    }
    values.update(overrides)
    return Settings(**values)


class FakeResponse:
    def __init__(self, data, status: int = 200):
        self.status_code = status
        self._data = data

    def json(self):
        return {"data": self._data}


class FakeClient:
    responses: list[FakeResponse] = []
    calls: list[dict] = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, params=None):
        type(self).calls.append({"url": url, "params": params or {}})
        return type(self).responses.pop(0)


def install(monkeypatch, responses: list[FakeResponse]) -> list[dict]:
    FakeClient.responses = list(responses)
    FakeClient.calls = []
    monkeypatch.setattr(lookup.httpx, "Client", FakeClient)
    return FakeClient.calls


def row(email: str = "reader@example.com", **overrides) -> dict:
    data = {
        "id": 7,
        "uuid": SUB_UUID,
        "email": email,
        "status": "enabled",
        "lists": [
            {
                "id": 3,
                "uuid": "2e7e4b51-f31b-418a-a120-e41800cb689f",
                "subscription_status": "confirmed",
            }
        ],
    }
    data.update(overrides)
    return data


def test_search_uses_documented_parameter_and_list_filter(monkeypatch) -> None:
    calls = install(
        monkeypatch,
        [FakeResponse({"results": [row()], "total": 1})],
    )

    result = lookup.find_subscriber(settings(), "Reader@Example.com")

    assert result == row()
    assert len(calls) == 1
    params = calls[0]["params"]
    assert "query" not in params
    assert params["search"] == "^reader@example\\.com$"
    assert params["list_id"] == 3
    assert params["page"] == 1


def test_plus_address_is_escaped_for_listmonks_regex_search(monkeypatch) -> None:
    calls = install(
        monkeypatch,
        [FakeResponse({"results": [row("reader+news@example.com")], "total": 1})],
    )

    result = lookup.find_subscriber(settings(), "reader+news@example.com")

    assert result is not None
    assert calls[0]["params"]["search"] == "^reader\\+news@example\\.com$"


def test_exact_match_is_required_even_when_search_returns_others(monkeypatch) -> None:
    install(
        monkeypatch,
        [
            FakeResponse(
                {
                    "results": [
                        row("someone-else@example.com", id=8),
                        row("reader@example.com"),
                    ],
                    "total": 2,
                }
            )
        ],
    )

    result = lookup.find_subscriber(settings(), "reader@example.com")

    assert result is not None
    assert result["id"] == 7


def test_unrelated_search_results_are_never_selected(monkeypatch) -> None:
    install(
        monkeypatch,
        [
            FakeResponse(
                {
                    "results": [
                        row("reader2@example.com", id=8),
                        row("reader+tag@example.com", id=9),
                    ],
                    "total": 2,
                }
            )
        ],
    )

    assert lookup.find_subscriber(settings(), "reader@example.com") is None


def test_pagination_finds_an_exact_match_on_a_later_page(monkeypatch) -> None:
    monkeypatch.setattr(lookup, "PAGE_SIZE", 2)
    calls = install(
        monkeypatch,
        [
            FakeResponse(
                {
                    "results": [
                        row("other1@example.com", id=8),
                        row("other2@example.com", id=9),
                    ],
                    "total": 3,
                }
            ),
            FakeResponse({"results": [row()], "total": 3}),
        ],
    )

    result = lookup.find_subscriber(settings(), "reader@example.com")

    assert result is not None
    assert result["id"] == 7
    assert [call["params"]["page"] for call in calls] == [1, 2]


def test_sql_permission_403_is_reported_as_unavailable(monkeypatch) -> None:
    install(monkeypatch, [FakeResponse({}, status=403)])

    with pytest.raises(lookup.LookupUnavailable) as excinfo:
        lookup.find_subscriber(settings(), "reader@example.com")

    assert "403" in str(excinfo.value)
    assert "reader@example.com" not in str(excinfo.value)


def test_fresh_lookup_uses_the_direct_subscriber_endpoint(monkeypatch) -> None:
    fresh = row(status="enabled")
    calls = install(
        monkeypatch,
        [
            FakeResponse({"results": [row()], "total": 1}),
            FakeResponse(fresh),
        ],
    )

    result = lookup.find_subscriber(settings(), "reader@example.com", fresh=True)

    assert result == fresh
    assert calls[1]["url"].endswith("/api/subscribers/7")
    assert calls[1]["params"] == {}


def test_transport_logs_drop_query_strings_and_addresses(caplog) -> None:
    logger = logging.getLogger("httpx")

    with caplog.at_level(logging.INFO, logger="httpx"):
        logger.info(
            'HTTP Request: %s %s "%s %d %s"',
            "GET",
            (
                "https://listmonk.example.com/api/subscribers"
                "?search=%5Ereader%40example.com%24&page=1"
            ),
            "HTTP/1.1",
            200,
            "OK",
        )

    assert "reader" not in caplog.text
    assert "search=" not in caplog.text
    assert "?[redacted]" in caplog.text
    assert "200" in caplog.text
