import httpx
import pytest

from newsletter.config import Settings
from newsletter.llm import LLM, LLMError, _parse_json, _retry_delay


def test_parse_json_accepts_fenced_object() -> None:
    assert _parse_json('```json\n{"ok": true}\n```') == {"ok": True}


def test_parse_json_finds_object_inside_prose() -> None:
    assert _parse_json('Here is the result: {"verdict": "pass"} done') == {
        "verdict": "pass"
    }


def test_parse_json_rejects_non_object() -> None:
    with pytest.raises(LLMError):
        _parse_json("[1, 2, 3]")


def test_parse_json_rejects_missing_object() -> None:
    with pytest.raises(LLMError):
        _parse_json("no json here")


def test_chat_json_retries_once_after_invalid_json(monkeypatch) -> None:
    llm = LLM(Settings(llm_api_key="test", llm_model="test-model"))
    replies = iter(["not json", '{"ok": true}'])
    monkeypatch.setattr(llm, "chat", lambda *args, **kwargs: next(replies))
    assert llm.chat_json("system", "user") == {"ok": True}


def test_retry_delay_honours_retry_after() -> None:
    response = httpx.Response(429, headers={"retry-after": "7"})
    assert _retry_delay(response, 0) == 7


def test_retry_delay_caps_retry_after() -> None:
    response = httpx.Response(429, headers={"retry-after": "999"})
    assert _retry_delay(response, 0) == 120


def test_retry_delay_falls_back_to_exponential_backoff() -> None:
    response = httpx.Response(429)
    assert _retry_delay(response, 0) == 5
    assert _retry_delay(response, 1) == 10
    assert _retry_delay(response, 10) == 60
