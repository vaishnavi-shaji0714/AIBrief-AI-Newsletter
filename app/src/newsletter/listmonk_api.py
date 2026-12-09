"""Read-only listmonk subscriber lookups that need no SQL permission.

listmonk's ``GET /api/subscribers`` accepts two query mechanisms:

* ``query`` is a raw SQL expression and requires ``subscribers:sql_query``.
  Production API users deliberately do not have that permission, so using it
  returns ``403``.
* ``search`` is a plain search term that listmonk turns into a case-insensitive
  regular expression over ``name`` and ``email``. It only needs
  ``subscribers:get`` (plus read access to the list being queried).

This module uses ``search`` exclusively. Because ``search`` is a regex and not
an exact match, every returned row is compared in Python before it is used.
The expression is anchored and escaped so an address such as
``reader+news@example.com`` is matched literally instead of being interpreted
as a regex quantifier.

The address must be sent as a query parameter, so a logging filter removes all
query strings and email-like text from httpx/httpcore request logs.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from newsletter.config import Settings
from newsletter.mailer import redact

# listmonk's search is applied with ``~*`` and returns at most ``per_page``
# rows. A full address normally produces one row, but paginate anyway so an
# unusual regex expansion can never hide the real subscriber.
PAGE_SIZE = 100
MAX_PAGES = 20

_URL_QUERY = re.compile(r"\?[^\s\"']*")


class LookupUnavailable(RuntimeError):
    """The subscriber lookup could not be completed safely."""


def configured(settings: Settings) -> bool:
    return bool(
        settings.listmonk_list_id
        and settings.listmonk_api_user
        and settings.listmonk_api_token
    )


def _auth(settings: Settings) -> tuple[str, str]:
    return (settings.listmonk_api_user, settings.listmonk_api_token)


def _base(settings: Settings) -> str:
    return settings.listmonk_url.rstrip("/")


def _search_pattern(email: str) -> str:
    """A literal, case-insensitive listmonk search expression for one address."""
    return f"^{re.escape(email)}$"


def sanitize_transport_text(text: str) -> str:
    """Keep addresses and query strings out of transport log messages."""
    return redact(_URL_QUERY.sub("?[redacted]", text))


class _TransportLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            original = record.getMessage()
        except Exception:
            return True
        cleaned = sanitize_transport_text(original)
        if cleaned != original:
            record.msg = cleaned
            record.args = ()
        return True


_FILTER_INSTALLED = False


def install_transport_log_filter() -> None:
    """Redact URLs/addresses from httpx's INFO request lines, once per process."""
    global _FILTER_INSTALLED
    if _FILTER_INSTALLED:
        return
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).addFilter(_TransportLogFilter())
    _FILTER_INSTALLED = True


install_transport_log_filter()


def _get(
    settings: Settings,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: float = 20,
) -> httpx.Response:
    try:
        with httpx.Client(timeout=timeout, auth=_auth(settings)) as client:
            return client.get(f"{_base(settings)}{path}", params=params)
    except httpx.HTTPError as exc:
        raise LookupUnavailable("listmonk subscriber lookup failed") from exc


def get_subscriber_by_id(
    settings: Settings, subscriber_id: int | str
) -> dict[str, Any] | None:
    """Fetch a subscriber by numeric ID; the direct, unambiguous endpoint."""
    if not configured(settings):
        raise LookupUnavailable("Subscriber lookup is not configured")
    response = _get(settings, f"/api/subscribers/{int(subscriber_id)}", timeout=15)
    if response.status_code in {400, 404}:
        return None
    if response.status_code >= 400:
        raise LookupUnavailable(
            f"listmonk subscriber lookup failed ({response.status_code})"
        )
    try:
        data = response.json()["data"]
    except (KeyError, TypeError, ValueError) as exc:
        raise LookupUnavailable(
            "listmonk subscriber lookup returned an unexpected response"
        ) from exc
    return data if isinstance(data, dict) else None


def find_subscriber(
    settings: Settings,
    email: str,
    *,
    fresh: bool = False,
) -> dict[str, Any] | None:
    """Return the subscriber whose address exactly matches, or ``None``.

    ``fresh=True`` re-reads the record through the direct ID endpoint after a
    match, which is what the messenger uses before handing a message to SMTP.
    """
    if not configured(settings):
        raise LookupUnavailable("Subscriber lookup is not configured")

    email = email.strip().lower()
    if not email:
        return None

    pattern = _search_pattern(email)
    page = 1
    seen = 0
    while page <= MAX_PAGES:
        response = _get(
            settings,
            "/api/subscribers",
            params={
                "search": pattern,
                "list_id": settings.listmonk_list_id,
                "page": page,
                "per_page": PAGE_SIZE,
            },
        )
        if response.status_code >= 400:
            raise LookupUnavailable(
                f"listmonk subscriber search failed ({response.status_code})"
            )
        try:
            payload = response.json()["data"]
            results = payload.get("results") or []
            total = int(payload.get("total") or 0)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise LookupUnavailable(
                "listmonk subscriber search returned an unexpected response"
            ) from exc

        for row in results:
            if not isinstance(row, dict):
                continue
            if str(row.get("email", "")).strip().lower() == email:
                if fresh and row.get("id"):
                    direct = get_subscriber_by_id(settings, row["id"])
                    if direct is None:
                        return None
                    if str(direct.get("email", "")).strip().lower() != email:
                        return None
                    return direct
                return row

        seen += len(results)
        if not results or (total and seen >= total):
            return None
        page += 1

    raise LookupUnavailable("listmonk subscriber search exceeded the page limit")
