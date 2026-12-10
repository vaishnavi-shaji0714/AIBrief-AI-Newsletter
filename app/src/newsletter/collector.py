from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import feedparser
import httpx

from newsletter.config import get_settings
from newsletter.db import connection
from newsletter.research import USER_AGENT, extract_text

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FeedResult:
    feed_url: str
    inserted: int
    error: str | None = None


def _published(entry: Any) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        return datetime(*parsed[:6], tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _summary(entry: Any) -> str | None:
    raw = entry.get("summary")
    if not raw and entry.get("content"):
        raw = entry["content"][0].get("value")
    if not raw:
        return None
    text = extract_text(raw)
    return text[:600] or None


def _feed_host(feed_url: str) -> str:
    try:
        return urlsplit(feed_url).hostname or "configured feed"
    except ValueError:
        return "configured feed"


def collect() -> list[FeedResult]:
    """Fetch every configured feed and upsert new items."""
    settings = get_settings()
    results: list[FeedResult] = []
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
    }

    with httpx.Client(
        timeout=30, follow_redirects=True, headers=headers
    ) as client:
        for index, feed_url in enumerate(settings.feed_urls, start=1):
            try:
                response = client.get(feed_url)
                response.raise_for_status()
                parsed = feedparser.parse(response.content)
                if parsed.bozo and not parsed.entries:
                    raise RuntimeError(f"Feed parse error: {parsed.bozo_exception}")
            except Exception as exc:  # one bad feed must not stop the others
                log.warning(
                    "Feed %d (%s) failed (%s)",
                    index,
                    _feed_host(feed_url),
                    type(exc).__name__,
                )
                results.append(FeedResult(feed_url, 0, str(exc)))
                continue

            rows: list[tuple] = []
            for entry in parsed.entries:
                title = html.unescape((entry.get("title") or "").strip())
                url = (entry.get("link") or "").strip()
                guid = (
                    entry.get("id")
                    or entry.get("guid")
                    or url
                )
                if not title or not url or not guid:
                    continue
                rows.append(
                    (
                        feed_url,
                        str(guid)[:500],
                        title[:300],
                        url[:2000],
                        _summary(entry),
                        _published(entry),
                    )
                )

            inserted = 0
            if rows:
                with connection("agent") as conn:
                    with conn.cursor() as cur:
                        cur.executemany(
                            """
                            INSERT INTO items
                                (feed_url, guid, title, url, summary, published_at)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            ON CONFLICT (feed_url, guid) DO NOTHING
                            """,
                            rows,
                        )
                        inserted = cur.rowcount
            results.append(FeedResult(feed_url, inserted))
            log.info("Feed %d (%s): %d new items", index, _feed_host(feed_url), inserted)

    return results
