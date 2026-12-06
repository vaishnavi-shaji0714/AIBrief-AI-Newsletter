from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx

USER_AGENT = (
    "Mozilla/5.0 (compatible; AIBriefBot/0.1; "
    "+https://aibrief.dev/privacy.html)"
)

_SCRIPT_STYLE = re.compile(
    r"(?is)<(script|style|noscript|svg|template)\b[^>]*>.*?</\1>"
)
_BLOCK_END = re.compile(
    r"(?i)</(?:p|div|li|h[1-6]|tr|section|article|blockquote|pre)>"
)
_BR = re.compile(r"(?i)<br\s*/?>")
_TAG = re.compile(r"(?s)<[^>]+>")
_SPACES = re.compile(r"[ \t\r\f\v]+")
_BLANKS = re.compile(r"\n\s*\n+")


class SourceItem(Protocol):
    id: int
    title: str
    url: str
    feed_url: str
    summary: str | None
    published_at: datetime | None


@dataclass(frozen=True)
class ResearchNote:
    item_id: int
    title: str
    url: str
    source_title: str
    feed_url: str
    published_at: datetime | None
    excerpt: str
    final_url: str
    status_code: int
    content_sha256: str


def extract_text(raw_html: str) -> str:
    """Turn a fetched page into readable plain text."""
    without_scripts = _SCRIPT_STYLE.sub(" ", raw_html)
    with_breaks = _BR.sub("\n", _BLOCK_END.sub("\n", without_scripts))
    text = _TAG.sub(" ", with_breaks)
    text = html.unescape(text)
    text = _SPACES.sub(" ", text)
    text = _BLANKS.sub("\n\n", text)
    return text.strip()


def fetch_source(
    client: httpx.Client,
    item: SourceItem,
    *,
    max_chars: int = 8000,
    min_chars: int = 300,
) -> ResearchNote:
    response = client.get(item.url)
    if response.status_code < 200 or response.status_code >= 300:
        raise RuntimeError(f"HTTP {response.status_code} for {item.url}")

    text = extract_text(response.text)
    if len(text) < min_chars:
        raise RuntimeError(
            f"Only {len(text)} characters of readable text at {item.url}; "
            "page may need JavaScript"
        )

    digest = hashlib.sha256(response.content).hexdigest()
    return ResearchNote(
        item_id=item.id,
        title=item.title,
        url=item.url,
        source_title=item.title,
        feed_url=item.feed_url,
        published_at=item.published_at,
        excerpt=text[:max_chars],
        final_url=str(response.url),
        status_code=response.status_code,
        content_sha256=digest,
    )
