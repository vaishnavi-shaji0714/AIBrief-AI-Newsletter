from __future__ import annotations

from dataclasses import dataclass

import httpx

from newsletter.models import Issue
from newsletter.urls import normalize_url

USER_AGENT = (
    "Mozilla/5.0 (compatible; AIBriefBot/0.1; "
    "+https://aibrief.dev/privacy.html)"
)


@dataclass(frozen=True)
class OpenedPage:
    url: str
    final_url: str
    status_code: int


def provenance_errors(issue: Issue, opened_pages: list[OpenedPage]) -> list[str]:
    known = set()
    for page in opened_pages:
        known.add(normalize_url(page.url))
        known.add(normalize_url(page.final_url))

    errors: list[str] = []
    for story in issue.stories:
        if normalize_url(str(story.source_url)) not in known:
            errors.append(
                f"stories[{story.id}].source_url was never opened: {story.source_url}"
            )
    return errors


def live_link_errors(issue: Issue, timeout: float = 20.0) -> list[str]:
    errors: list[str] = []
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"}
    with httpx.Client(
        timeout=timeout, follow_redirects=True, headers=headers
    ) as client:
        seen: set[str] = set()
        for story in issue.stories:
            url = str(story.source_url)
            if url in seen:
                continue
            seen.add(url)
            try:
                response = client.get(url)
            except httpx.HTTPError as exc:
                errors.append(f"{url}: {type(exc).__name__}")
                continue
            if response.status_code < 200 or response.status_code >= 300:
                errors.append(f"{url}: HTTP {response.status_code}")
    return errors


def link_errors(
    issue: Issue,
    opened_pages: list[OpenedPage],
    *,
    check_live: bool = True,
    timeout: float = 20.0,
) -> list[str]:
    errors = provenance_errors(issue, opened_pages)
    if check_live:
        errors.extend(live_link_errors(issue, timeout=timeout))
    return errors
