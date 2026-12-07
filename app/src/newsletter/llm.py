from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

from newsletter.config import Settings

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    pass


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    """Honour Retry-After, otherwise back off 5s, 10s, 20s, ... up to 60s."""
    raw = response.headers.get("retry-after")
    if raw:
        seconds: float | None = None
        try:
            seconds = float(raw)
        except ValueError:
            try:
                when = parsedate_to_datetime(raw)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                seconds = (when - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                seconds = None
        if seconds and seconds > 0:
            return min(seconds, 120)
    return min(5 * (2**attempt), 60)


def _parse_json(text: str) -> dict:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("Model did not return a JSON object") from None
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError(f"Model returned invalid JSON: {exc}") from None
    if not isinstance(value, dict):
        raise LLMError("Model JSON must be an object")
    return value


def list_models(
    base_url: str, api_key: str, *, timeout: float = 30
) -> list[dict]:
    """Return the provider's model list for the configured key."""
    if not api_key:
        raise LLMError("LLM_API_KEY is not set")
    url = f"{base_url.rstrip('/')}/models"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(url, headers=headers)
    except httpx.TransportError as exc:
        raise LLMError(f"Could not reach {url}: {exc}") from exc
    if response.status_code >= 400:
        raise LLMError(
            f"Model list failed ({response.status_code}): {response.text[:500]}"
        )
    try:
        body = response.json()
    except ValueError as exc:
        raise LLMError(f"Model list was not JSON: {exc}") from None
    models = body.get("data") if isinstance(body, dict) else None
    if not isinstance(models, list):
        raise LLMError("Model list response did not contain a 'data' list")
    return [model for model in models if isinstance(model, dict)]


class LLM:
    """One OpenAI-compatible chat model used for every pipeline role."""

    def __init__(self, settings: Settings):
        if not settings.llm_api_key:
            raise LLMError("LLM_API_KEY is not set")
        if not settings.llm_model:
            raise LLMError(
                "LLM_MODEL is not set. Run 'python -m newsletter.cli models' "
                "to list valid model IDs for your key."
            )
        self.base_url = settings.llm_base_url.rstrip("/")
        self.api_key = settings.llm_api_key
        self.model = settings.llm_model
        self.timeout = settings.llm_timeout_seconds
        self.max_retries = max(0, settings.llm_max_retries)
        self.max_tokens = max(256, settings.llm_max_tokens)

    def chat(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = False,
        temperature: float = 0.4,
        max_tokens: int | None = None,
    ) -> str:
        payload: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens or self.max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"

        response: httpx.Response | None = None
        with httpx.Client(timeout=self.timeout) as client:
            for attempt in range(self.max_retries + 1):
                try:
                    response = client.post(url, headers=headers, json=payload)
                    if (
                        response.status_code == 400
                        and json_mode
                        and "response_format" in payload
                    ):
                        # Some compatible providers do not support response_format.
                        log.warning(
                            "Model rejected response_format; retrying without it"
                        )
                        payload.pop("response_format", None)
                        response = client.post(url, headers=headers, json=payload)
                except httpx.TransportError as exc:
                    if attempt < self.max_retries:
                        delay = min(5 * (2**attempt), 60)
                        log.warning(
                            "Model transport error (%s); retrying in %ss",
                            exc,
                            delay,
                        )
                        time.sleep(delay)
                        continue
                    raise LLMError(f"Model request failed: {exc}") from exc

                if (
                    response.status_code in RETRYABLE_STATUS
                    and attempt < self.max_retries
                ):
                    delay = _retry_delay(response, attempt)
                    log.warning(
                        "Model returned %s (%s); retrying in %.0fs",
                        response.status_code,
                        self.model,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                break

        if response is None:
            raise LLMError("Model request was not attempted")
        if response.status_code >= 400:
            raise LLMError(
                f"Model request failed ({response.status_code}): "
                f"{response.text[:500]}"
            )

        try:
            body = response.json()
            usage = body.get("usage") or {}
            if usage:
                log.info(
                    "Model %s tokens: prompt=%s completion=%s total=%s",
                    self.model,
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                    usage.get("total_tokens"),
                )
            return body["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMError(f"Unexpected model response: {exc}") from None

    def chat_json(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.4,
        max_tokens: int | None = None,
    ) -> dict:
        last_error: LLMError | None = None
        for attempt in range(2):
            text = self.chat(
                system,
                user,
                json_mode=True,
                temperature=max(0.1, temperature - 0.1 * attempt),
                max_tokens=max_tokens,
            )
            try:
                return _parse_json(text)
            except LLMError as exc:
                last_error = exc
                if attempt == 0:
                    log.warning("Model returned invalid JSON; retrying once: %s", exc)
        raise last_error or LLMError("Model returned invalid JSON")
