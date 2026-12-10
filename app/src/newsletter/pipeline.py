from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from newsletter.checks.link_check import (
    OpenedPage,
    live_link_errors,
    provenance_errors,
)
from newsletter.checks.schema_check import schema_errors, validate_issue
from newsletter.checks.style_check import check_style, format_violations
from newsletter.config import Settings, get_settings
from newsletter.db import connection
from newsletter.llm import LLM
from newsletter.models import Issue
from newsletter.prompts import (
    PICK_SYSTEM,
    REPAIR_SYSTEM,
    REVIEW_SYSTEM,
    WRITE_SYSTEM,
)
from newsletter.research import ResearchNote, USER_AGENT, fetch_source
from newsletter.urls import normalize_url

log = logging.getLogger(__name__)


class PipelineError(RuntimeError):
    pass


class ExistingIssueError(PipelineError):
    def __init__(self, issue_date: date, channel: str, status: str):
        self.issue_date = issue_date
        self.channel = channel
        self.status = status
        super().__init__(
            f"An active {channel} issue already exists for {issue_date} "
            f"(status={status})"
        )


@dataclass(frozen=True)
class Candidate:
    id: int
    title: str
    url: str
    summary: str | None
    feed_url: str
    published_at: datetime | None
    fetched_at: datetime


def _now(settings: Settings) -> datetime:
    return datetime.now(settings.tzinfo)


def _title_key(title: str) -> str:
    return re.sub(r"\W+", " ", title.lower()).strip()


def _recent_sent_urls(conn, days: int = 14) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT stories FROM issues
            WHERE status = 'sent' AND sent_at > now() - make_interval(days => %s)
            """,
            (days,),
        )
        rows = cur.fetchall()
    urls: set[str] = set()
    for row in rows:
        for story in row["stories"] or []:
            url = story.get("source_url")
            if url:
                urls.add(normalize_url(url))
    return urls


def load_candidates(conn, *, limit: int = 120) -> list[Candidate]:
    sent = _recent_sent_urls(conn)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, title, url, summary, feed_url, published_at, fetched_at
            FROM items
            WHERE COALESCE(published_at, fetched_at) >= now() - interval '10 days'
            ORDER BY COALESCE(published_at, fetched_at) DESC
            LIMIT 300
            """
        )
        rows = cur.fetchall()

    candidates: list[Candidate] = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for row in rows:
        url_key = normalize_url(row["url"])
        title_key = _title_key(row["title"])
        if url_key in sent or url_key in seen_urls or title_key in seen_titles:
            continue
        seen_urls.add(url_key)
        seen_titles.add(title_key)
        candidates.append(
            Candidate(
                id=row["id"],
                title=row["title"],
                url=row["url"],
                summary=row["summary"],
                feed_url=row["feed_url"],
                published_at=row["published_at"],
                fetched_at=row["fetched_at"],
            )
        )
        if len(candidates) >= limit:
            break
    return candidates


def _candidate_payload(
    candidates: list[Candidate], *, summary_chars: int = 400
) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for candidate in candidates:
        payload.append(
            {
                "item_id": candidate.id,
                "title": candidate.title,
                "source": candidate.feed_url,
                "published": candidate.published_at.isoformat()
                if candidate.published_at
                else None,
                "summary": (candidate.summary or "")[:summary_chars],
            }
        )
    return payload


def pick_items(
    llm: LLM, candidates: list[Candidate], *, summary_chars: int = 400
) -> list[Candidate]:
    if len(candidates) < 3:
        raise PipelineError(
            f"Only {len(candidates)} candidate items; need at least 3. Run collect first."
        )
    payload = json.dumps(
        {
            "candidates": _candidate_payload(
                candidates, summary_chars=summary_chars
            )
        },
        ensure_ascii=False,
    )
    # Picking only needs a small JSON list. Capping it keeps the prompt plus
    # completion under a low tokens-per-minute limit.
    result = llm.chat_json(
        PICK_SYSTEM, payload, temperature=0.3, max_tokens=2048
    )

    picks = result.get("picks")
    if not isinstance(picks, list):
        raise PipelineError("Picker did not return a 'picks' list")

    by_id = {candidate.id: candidate for candidate in candidates}
    selected: list[Candidate] = []
    seen: set[int] = set()
    for pick in picks:
        if isinstance(pick, dict):
            raw_id = pick.get("item_id")
        else:
            raw_id = pick
        try:
            item_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        if item_id in seen or item_id not in by_id:
            continue
        seen.add(item_id)
        selected.append(by_id[item_id])
        if len(selected) == 4:
            break

    if len(selected) < 3:
        raise PipelineError(
            f"Picker chose {len(selected)} valid stories; need 3 or 4"
        )
    return selected


def research_sources(
    candidates: list[Candidate], *, max_chars: int = 8000
) -> tuple[list[ResearchNote], list[OpenedPage]]:
    notes: list[ResearchNote] = []
    opened: list[OpenedPage] = []
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
    }
    with httpx.Client(
        timeout=30, follow_redirects=True, headers=headers
    ) as client:
        for index, candidate in enumerate(candidates, start=1):
            try:
                note = fetch_source(client, candidate, max_chars=max_chars)
            except Exception as exc:
                raise PipelineError(
                    f"Research failed for {candidate.url}: {exc}"
                ) from exc
            notes.append(note)
            opened.append(
                OpenedPage(
                    url=note.url,
                    final_url=note.final_url,
                    status_code=note.status_code,
                )
            )
            log.info(
                "Researched source %d/%d (%d chars)",
                index,
                len(candidates),
                len(note.excerpt),
            )
    return notes, opened


def _research_payload(notes: list[ResearchNote]) -> list[dict[str, Any]]:
    return [
        {
            "item_id": note.item_id,
            "title": note.title,
            "source_title": note.source_title,
            "source_url": note.url,
            "final_url": note.final_url,
            "published_at": note.published_at.isoformat()
            if note.published_at
            else None,
            "excerpt": note.excerpt,
        }
        for note in notes
    ]


FIELD_LIMITS = {
    "subject": 80,
    "preheader": 120,
    "intro": 500,
    "headline": 90,
    "body": 900,
    "why": 320,
    "take": 240,
    "source_title": 140,
}


def _fit_text(value: object, limit: int) -> str:
    """Trim an over-long field at a sentence boundary, as a last resort.

    The prompts ask the model for the limits, and the schema still rejects
    anything invalid. This only prevents a good draft from being thrown away
    because one field ran a few characters long.
    """
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    floor = int(limit * 0.6)
    for separator in (". ", "! ", "? ", "; ", ", "):
        position = cut.rfind(separator)
        if position >= floor:
            return cut[: position + len(separator)].rstrip()
    return cut.rstrip()


def _normalise(data: dict, issue_date: date, settings: Settings) -> dict:
    data = dict(data or {})
    # Repair prompts sometimes echo their wrapper instead of returning the
    # issue object itself. Accept the nested object rather than failing.
    nested = data.get("draft")
    if isinstance(nested, dict):
        data = dict(nested)
    for field, limit in FIELD_LIMITS.items():
        if field in data:
            data[field] = _fit_text(data[field], limit)
    stories = data.get("stories")
    if isinstance(stories, list):
        for story in stories:
            if not isinstance(story, dict):
                continue
            for field, limit in FIELD_LIMITS.items():
                if field in story:
                    story[field] = _fit_text(story[field], limit)
    data["issue_date"] = issue_date.isoformat()
    data["generated_at"] = _now(settings).isoformat(timespec="seconds")
    data["model"] = settings.llm_model
    return data


def _validate_with_repair(
    llm: LLM,
    settings: Settings,
    data: dict,
    issue_date: date,
    notes: list[ResearchNote],
    problems: list[str] | None = None,
    *,
    max_attempts: int = 2,
) -> Issue:
    data = _normalise(data, issue_date, settings)
    last_errors = list(problems or [])

    for attempt in range(max_attempts + 1):
        errors = schema_errors(data)
        if not errors and not last_errors:
            return validate_issue(data)

        if attempt == max_attempts:
            all_errors = last_errors + errors
            raise PipelineError(
                "Draft still fails schema: " + "; ".join(all_errors[:8])
            )

        log.warning(
            "Draft validation failed (attempt %s): %s",
            attempt + 1,
            (last_errors + errors)[:5],
        )
        repaired = llm.chat_json(
            REPAIR_SYSTEM,
            json.dumps(
                {
                    "draft": data,
                    "research": _research_payload(notes),
                    "problems": last_errors + errors,
                },
                ensure_ascii=False,
            ),
            temperature=0.2,
        )
        data = _normalise(repaired, issue_date, settings)
        last_errors = []

    raise PipelineError("Unreachable repair state")


def generate_issue(
    llm: LLM,
    settings: Settings,
    issue_date: date,
    notes: list[ResearchNote],
) -> Issue:
    raw = llm.chat_json(
        WRITE_SYSTEM,
        json.dumps(
            {
                "issue_date": issue_date.isoformat(),
                "research": _research_payload(notes),
            },
            ensure_ascii=False,
        ),
        temperature=0.5,
    )
    issue = _validate_with_repair(llm, settings, raw, issue_date, notes)

    review = llm.chat_json(
        REVIEW_SYSTEM,
        json.dumps(
            {
                "issue": issue.as_contract_dict(),
                "research": _research_payload(notes),
            },
            ensure_ascii=False,
        ),
        temperature=0.2,
    )
    raw_notes = review.get("notes") or []
    if isinstance(raw_notes, str):
        raw_notes = [raw_notes]
    review_notes = [str(note) for note in raw_notes]
    verdict = str(review.get("verdict", "")).strip().lower()
    if review_notes and verdict != "pass":
        issue = _validate_with_repair(
            llm,
            settings,
            issue.as_contract_dict(),
            issue_date,
            notes,
            problems=review_notes,
            max_attempts=1,
        )
    elif verdict == "fix" and not review_notes:
        raise PipelineError("Reviewer asked for fixes but gave no notes")

    violations = format_violations(check_style(issue))
    if violations:
        log.warning("Style violations: %s", violations[:5])
        issue = _validate_with_repair(
            llm,
            settings,
            issue.as_contract_dict(),
            issue_date,
            notes,
            problems=violations,
            max_attempts=1,
        )
        remaining = format_violations(check_style(issue))
        if remaining:
            raise PipelineError(
                "Style check failed after repair: " + "; ".join(remaining[:8])
            )

    return issue


def _no_expiry(settings: Settings) -> datetime:
    """Drafts do not expire. The column is retained for older databases."""
    return datetime(9999, 12, 31, 23, 59, 59, tzinfo=settings.tzinfo)


def _channel(settings: Settings) -> str:
    return "practice" if settings.practice_mode else "live"


def _active_issue(cur, issue_date: date) -> dict | None:
    cur.execute(
        """
        SELECT channel::text AS channel, status::text AS status
        FROM issues
        WHERE issue_date = %s AND status <> 'discarded'
        ORDER BY created_at
        LIMIT 1
        """,
        (issue_date,),
    )
    return cur.fetchone()


def find_existing_issue(issue_date: date) -> dict | None:
    """Return a non-discarded issue for the date, regardless of channel."""
    with connection("agent") as conn:
        with conn.cursor() as cur:
            return _active_issue(cur, issue_date)


def save_draft(
    issue: Issue,
    notes: list[ResearchNote],
    opened: list[OpenedPage],
    settings: Settings,
) -> str:
    discard_at = _no_expiry(settings)
    stories = issue.as_contract_dict()["stories"]

    with connection("agent") as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"aibrief.daily.issue:{issue.issue_date.isoformat()}",),
            )
            existing = _active_issue(cur, issue.issue_date)
            if existing:
                raise ExistingIssueError(
                    issue.issue_date,
                    existing["channel"],
                    existing["status"],
                )

            cur.execute(
                """
                INSERT INTO issues
                    (issue_date, channel, status, subject, preheader, intro,
                     stories, model, generated_at, discard_at)
                VALUES (%s, %s, 'draft', %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    issue.issue_date,
                    _channel(settings),
                    issue.subject,
                    issue.preheader,
                    issue.intro,
                    Jsonb(stories),
                    issue.model_name,
                    issue.generated_at,
                    discard_at,
                ),
            )
            issue_id = str(cur.fetchone()["id"])

            by_url = {normalize_url(note.url): note for note in notes}
            rows = []
            for page in opened:
                note = by_url[normalize_url(page.url)]
                rows.append(
                    (
                        issue_id,
                        page.url,
                        page.final_url,
                        page.status_code,
                        note.content_sha256,
                        note.excerpt,
                    )
                )
            cur.executemany(
                """
                INSERT INTO opened_pages
                    (issue_id, url, final_url, status_code, content_sha256, excerpt)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (issue_id, url) DO NOTHING
                """,
                rows,
            )

    log.info("Saved draft %s for %s", issue_id, issue.issue_date)
    return issue_id


def run_pipeline(issue_date: date | None = None) -> str:
    settings = get_settings()
    local_now = _now(settings)
    day = issue_date or local_now.date()
    if day > local_now.date():
        raise PipelineError("Cannot draft an issue for a future date")

    log.info("Draft pipeline started issue_date=%s timezone=%s", day, settings.tz)
    existing = find_existing_issue(day)
    if existing:
        raise ExistingIssueError(day, existing["channel"], existing["status"])

    with connection("agent") as conn:
        candidates = load_candidates(conn, limit=settings.llm_pick_limit)

    log.info("Loaded %s candidates", len(candidates))
    llm = LLM(settings)
    selected = pick_items(
        llm,
        candidates,
        summary_chars=settings.llm_candidate_summary_chars,
    )
    log.info("Picked %s stories", len(selected))

    log.info("Research started sources=%d", len(selected))
    notes, opened = research_sources(
        selected, max_chars=settings.research_excerpt_chars
    )
    log.info("Research completed sources=%d", len(notes))
    log.info("Draft generation and validation started issue_date=%s", day)
    issue = generate_issue(llm, settings, day, notes)
    log.info("Draft content generated and validated for %s", day)

    opened_errors = provenance_errors(issue, opened)
    if opened_errors:
        log.warning("Provenance failed: %s", opened_errors[:5])
        issue = _validate_with_repair(
            llm,
            settings,
            issue.as_contract_dict(),
            day,
            notes,
            problems=opened_errors,
            max_attempts=1,
        )
        opened_errors = provenance_errors(issue, opened)
        if opened_errors:
            raise PipelineError(
                "Sources were not opened: " + "; ".join(opened_errors)
            )

    link_errors = live_link_errors(issue)
    if link_errors:
        raise PipelineError("Link check failed: " + "; ".join(link_errors))

    log.info("Persisting draft issue_date=%s", day)
    return save_draft(issue, notes, opened, settings)
