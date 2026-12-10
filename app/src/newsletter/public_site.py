from __future__ import annotations

import json
import math
from datetime import date, datetime, time, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from newsletter.auth import SESSION_COOKIE, verify_session_token
from newsletter.config import get_settings
from newsletter.db import connection
from newsletter.sharing import (
    GITHUB_REPOSITORY_URL,
    PUBLIC_ISSUE_STATUSES,
    share_links,
    story_permalink,
)

router = APIRouter()
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

# Rendered safely: the values come from a local constant, never user input.
# Keeping it derived means the SQL and the sharing rules cannot drift apart.
_PUBLIC_STATUS_SQL = "(" + ", ".join(
    f"'{status}'" for status in sorted(PUBLIC_ISSUE_STATUSES)
) + ")"

PAGE_SIZE = 12
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def format_date(value: date | datetime | str, style: str = "long") -> str:
    """Human date without platform-specific strftime directives."""
    if isinstance(value, str):
        value = date.fromisoformat(value)
    if isinstance(value, datetime):
        value = value.date()
    month = MONTHS[value.month - 1]
    if style == "short":
        month = month[:3]
    return f"{value.day} {month} {value.year}"


TEMPLATES.env.globals["format_date"] = format_date
# Sharing helpers are shared with the newsletter HTML so the website and the
# email cannot drift apart, and so both are covered by one test module.
TEMPLATES.env.globals["share_links"] = share_links
TEMPLATES.env.globals["story_permalink"] = story_permalink
TEMPLATES.env.globals["github_repository"] = GITHUB_REPOSITORY_URL


def _is_signed_in(request: Request) -> bool:
    """True when the request carries a valid reader session cookie.

    Only the boolean is exposed to templates. The address itself stays out of
    the shared context so no public page can render a reader's email by
    accident.
    """
    settings = get_settings()
    token = request.cookies.get(SESSION_COOKIE)
    if not token or not settings.session_secret:
        return False
    return bool(
        verify_session_token(
            token, settings.session_secret, settings.session_ttl_days
        )
    )


def _base_context(
    request: Request, *, title: str, description: str, canonical: str
) -> dict:
    settings = get_settings()
    return {
        "request": request,
        "site_name": settings.newsletter_name,
        "site_url": settings.site_url.rstrip("/"),
        "owner_name": settings.owner_name,
        "contact_email": settings.from_email,
        "year": datetime.now(settings.tzinfo).year,
        "title": title,
        "description": description,
        "canonical": canonical,
        "session_days": settings.session_ttl_days,
        "signed_in": _is_signed_in(request),
    }


def _stories(row: dict) -> list[dict]:
    stories = row.get("stories") or []
    if isinstance(stories, str):
        stories = json.loads(stories)
    return stories


def _read_minutes(intro: str, stories: list[dict]) -> int:
    words = len(intro.split())
    for story in stories:
        words += len(str(story.get("body", "")).split())
        words += len(str(story.get("why", "")).split())
        words += len(str(story.get("take", "")).split())
    return max(1, round(words / 220))


def _set_statement_timeout(cur, timeout_ms: int | None) -> None:
    if timeout_ms is None:
        return
    if not 1 <= timeout_ms <= 10_000:
        raise ValueError("statement_timeout_ms must be between 1 and 10000")
    cur.execute("SET TRANSACTION READ ONLY")
    cur.execute(
        "SELECT set_config('statement_timeout', %s, true)",
        (f"{timeout_ms}ms",),
    )


def _issue_rows(
    limit: int, offset: int = 0, *, statement_timeout_ms: int | None = None
) -> list[dict]:
    with connection("app") as conn:
        with conn.cursor() as cur:
            _set_statement_timeout(cur, statement_timeout_ms)
            cur.execute(
                f"""
                SELECT id, issue_date, subject, preheader, intro, stories, sent_at
                FROM issues
                WHERE status IN {_PUBLIC_STATUS_SQL}
                  AND channel = 'live'
                  AND issue_date <= CURRENT_DATE
                ORDER BY issue_date DESC, created_at DESC
                LIMIT %s OFFSET %s
                """,
                (limit, offset),
            )
            return cur.fetchall()


def _issue_count() -> int:
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT count(*) AS n
                FROM issues
                WHERE status IN {_PUBLIC_STATUS_SQL}
                  AND channel = 'live'
                  AND issue_date <= CURRENT_DATE
                """
            )
            return int(cur.fetchone()["n"])


def _issue_by_date(
    issue_date: date, *, statement_timeout_ms: int | None = None
) -> dict | None:
    with connection("app") as conn:
        with conn.cursor() as cur:
            _set_statement_timeout(cur, statement_timeout_ms)
            cur.execute(
                f"""
                SELECT id, issue_date, subject, preheader, intro, stories, sent_at
                FROM issues
                WHERE issue_date = %s
                  AND status IN {_PUBLIC_STATUS_SQL}
                  AND channel = 'live'
                  AND issue_date <= CURRENT_DATE
                """,
                (issue_date,),
            )
            return cur.fetchone()


def _neighbours(issue_date: date) -> tuple[dict | None, dict | None]:
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT issue_date, subject FROM issues
                WHERE status IN {_PUBLIC_STATUS_SQL}
                  AND channel = 'live'
                  AND issue_date < %s
                ORDER BY issue_date DESC LIMIT 1
                """,
                (issue_date,),
            )
            older = cur.fetchone()
            cur.execute(
                f"""
                SELECT issue_date, subject FROM issues
                WHERE status IN {_PUBLIC_STATUS_SQL}
                  AND channel = 'live'
                  AND issue_date > %s
                  AND issue_date <= CURRENT_DATE
                ORDER BY issue_date ASC LIMIT 1
                """,
                (issue_date,),
            )
            newer = cur.fetchone()
    return older, newer


def _search_pattern(query: str) -> str:
    """Escape LIKE metacharacters so a search cannot become a wildcard scan."""
    escaped = (
        query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    return f"%{escaped}%"


def search_issues(
    query: str, limit: int = 50, *, statement_timeout_ms: int | None = None
) -> list[dict]:
    """Search published issues. Used by the HTML page, API, and MCP tools."""
    query = (query or "").strip()[:120]
    if not query:
        return []
    pattern = _search_pattern(query)
    with connection("app") as conn:
        with conn.cursor() as cur:
            _set_statement_timeout(cur, statement_timeout_ms)
            cur.execute(
                f"""
                SELECT id, issue_date, subject, preheader, intro, stories, sent_at
                FROM issues
                WHERE status IN {_PUBLIC_STATUS_SQL}
                  AND channel = 'live'
                  AND issue_date <= CURRENT_DATE
                  AND (
                    subject ILIKE %s ESCAPE '\\'
                    OR preheader ILIKE %s ESCAPE '\\'
                    OR intro ILIKE %s ESCAPE '\\'
                    OR stories::text ILIKE %s ESCAPE '\\'
                  )
                ORDER BY issue_date DESC
                LIMIT %s
                """,
                (pattern, pattern, pattern, pattern, max(1, min(limit, 100))),
            )
            return cur.fetchall()


def _canonical_issue(issue_date: date) -> str:
    return f"{get_settings().site_url.rstrip('/')}/archive/{issue_date.isoformat()}"


def _issue_markdown(row: dict) -> str:
    stories = _stories(row)
    canonical = _canonical_issue(row["issue_date"])
    lines = [
        f"# {row['subject']}",
        "",
        f"*{format_date(row['issue_date'])} · {len(stories)} stories · "
        f"{_read_minutes(row['intro'], stories)} min read*",
        "",
        row["preheader"],
        "",
        row["intro"],
        "",
    ]
    for story in stories:
        lines.extend(
            [
                f"## {story['headline']}",
                "",
                story["body"],
                "",
                f"**Why it matters:** {story['why']}",
                "",
                f"**What to try:** {story['take']}",
                "",
                f"Source: [{story['source_title']}]({story['source_url']})",
                "",
                "---",
                "",
            ]
        )
    lines.extend(
        [
            f"[Read on the site]({canonical}) · "
            f"[JSON]({canonical}.json) · "
            f"[Subscribe]({get_settings().site_url.rstrip('/')}/#subscribe)",
            "",
        ]
    )
    return "\n".join(lines)


def _issue_text(row: dict) -> str:
    """Plain-text rendering for JSON Feed's content_text field."""
    stories = _stories(row)
    canonical = _canonical_issue(row["issue_date"])
    lines = [
        row["subject"],
        "",
        f"{format_date(row['issue_date'])} · {len(stories)} stories · "
        f"{_read_minutes(row['intro'], stories)} min read",
        "",
        row["preheader"],
        "",
        row["intro"],
        "",
    ]
    for story in stories:
        lines.extend(
            [
                story["headline"],
                "",
                story["body"],
                "",
                f"Why it matters: {story['why']}",
                "",
                f"What to try: {story['take']}",
                "",
                f"Source: {story['source_title']} ({story['source_url']})",
                "",
                "---",
                "",
            ]
        )
    lines.append(f"Read on the site: {canonical}")
    return "\n".join(lines)


def _issue_json(row: dict) -> dict:
    stories = _stories(row)
    canonical = _canonical_issue(row["issue_date"])
    return {
        "schema_version": "1.0",
        "issue_date": row["issue_date"].isoformat(),
        "subject": row["subject"],
        "preheader": row["preheader"],
        "intro": row["intro"],
        "read_minutes": _read_minutes(row["intro"], stories),
        "stories": stories,
        "url": canonical,
        "markdown_url": f"{canonical}.md",
        "json_url": f"{canonical}.json",
        "sent_at": row["sent_at"].isoformat() if row["sent_at"] else None,
    }


@router.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    recent = _issue_rows(6)
    latest = recent[0] if recent else None
    context = _base_context(
        request,
        title="The AI Brief — AI news for people who ship software",
        description=(
            "One short email a day about what changed in AI, why it matters for "
            "building software, and what to try next. Sources linked. Human approved."
        ),
        canonical=get_settings().site_url.rstrip("/") + "/",
    )
    context.update(
        {
            "latest": latest,
            "recent": recent[1:],
        }
    )
    return TEMPLATES.TemplateResponse(request, "public/home.html", context)


@router.get("/archive", response_class=HTMLResponse)
@router.get("/archive/", response_class=HTMLResponse, include_in_schema=False)
def archive(request: Request) -> HTMLResponse:
    settings = get_settings()
    try:
        page = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page = 1

    total = _issue_count()
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(page, pages)
    rows = _issue_rows(PAGE_SIZE, (page - 1) * PAGE_SIZE)
    canonical = settings.site_url.rstrip("/") + "/archive"
    if page > 1:
        canonical += f"?page={page}"

    context = _base_context(
        request,
        title=f"{settings.newsletter_name} · Archive",
        description="Every issue of The AI Brief, newest first.",
        canonical=canonical,
    )
    context.update(
        {
            "issues": rows,
            "page": page,
            "pages": pages,
            "total": total,
            "has_prev": page > 1,
            "has_next": page < pages,
        }
    )
    return TEMPLATES.TemplateResponse(request, "public/archive.html", context)


@router.get("/latest")
def latest() -> RedirectResponse:
    rows = _issue_rows(1)
    if not rows:
        return RedirectResponse("/archive", status_code=307)
    return RedirectResponse(
        f"/archive/{rows[0]['issue_date'].isoformat()}", status_code=307
    )


@router.get("/articles")
def articles() -> RedirectResponse:
    """Short, memorable alias for the published archive."""
    return RedirectResponse("/archive", status_code=307)


@router.get("/about", response_class=HTMLResponse)
def about(request: Request) -> HTMLResponse:
    settings = get_settings()
    context = _base_context(
        request,
        title=f"{settings.newsletter_name} · About",
        description="What The AI Brief is, who it is for, and how often it arrives.",
        canonical=settings.site_url.rstrip("/") + "/about",
    )
    return TEMPLATES.TemplateResponse(request, "public/about.html", context)


@router.get("/how", response_class=HTMLResponse)
@router.get("/how-it-is-made", response_class=HTMLResponse, include_in_schema=False)
def how(request: Request) -> HTMLResponse:
    settings = get_settings()
    context = _base_context(
        request,
        title=f"{settings.newsletter_name} · How it is made",
        description="The collect, pick, research, write, check, approve, send, and publish steps.",
        canonical=settings.site_url.rstrip("/") + "/how",
    )
    return TEMPLATES.TemplateResponse(request, "public/how.html", context)


@router.get("/search", response_class=HTMLResponse)
def search(request: Request) -> HTMLResponse:
    settings = get_settings()
    query = (request.query_params.get("q") or "").strip()[:120]
    results = search_issues(query) if query else []
    canonical = settings.site_url.rstrip("/") + "/search"
    if query:
        from urllib.parse import quote

        canonical += f"?q={quote(query)}"
    context = _base_context(
        request,
        title=f"{settings.newsletter_name} · Search",
        description="Search published issues of The AI Brief.",
        canonical=canonical,
    )
    context.update({"query": query, "results": results, "total": len(results)})
    return TEMPLATES.TemplateResponse(request, "public/search.html", context)


@router.get("/api/search")
def api_search(q: str = "") -> JSONResponse:
    query = (q or "").strip()[:120]
    rows = search_issues(query) if query else []
    return JSONResponse(
        {
            "query": query,
            "count": len(rows),
            "results": [
                {
                    "issue_date": row["issue_date"].isoformat(),
                    "subject": row["subject"],
                    "preheader": row["preheader"],
                    "url": _canonical_issue(row["issue_date"]),
                }
                for row in rows
            ],
        }
    )


@router.get("/archive/{issue_date}.md")
def issue_markdown(issue_date: str) -> Response:
    try:
        wanted = date.fromisoformat(issue_date)
    except ValueError:
        raise HTTPException(status_code=404, detail="Issue not found") from None
    row = _issue_by_date(wanted)
    if not row:
        raise HTTPException(status_code=404, detail="Issue not found")
    return Response(
        _issue_markdown(row),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'inline; filename="{wanted.isoformat()}.md"'
        },
    )


@router.get("/archive/{issue_date}.json")
def issue_json(issue_date: str) -> JSONResponse:
    try:
        wanted = date.fromisoformat(issue_date)
    except ValueError:
        raise HTTPException(status_code=404, detail="Issue not found") from None
    row = _issue_by_date(wanted)
    if not row:
        raise HTTPException(status_code=404, detail="Issue not found")
    return JSONResponse(_issue_json(row))


@router.get("/archive/{issue_date}", response_class=HTMLResponse)
@router.get("/archive/{issue_date}/", response_class=HTMLResponse, include_in_schema=False)
def issue(request: Request, issue_date: str) -> HTMLResponse:
    try:
        wanted = date.fromisoformat(issue_date)
    except ValueError:
        raise HTTPException(status_code=404, detail="Issue not found") from None

    row = _issue_by_date(wanted)
    if not row:
        raise HTTPException(status_code=404, detail="Issue not found")

    settings = get_settings()
    older, newer = _neighbours(wanted)
    canonical = _canonical_issue(wanted)
    context = _base_context(
        request,
        title=f"{row['subject']} · {settings.newsletter_name}",
        description=row["preheader"],
        canonical=canonical,
    )
    context.update(
        {
            "issue": row,
            "stories": _stories(row),
            "read_minutes": _read_minutes(row["intro"], _stories(row)),
            "older": older,
            "newer": newer,
        }
    )
    return TEMPLATES.TemplateResponse(request, "public/issue.html", context)


@router.get("/privacy", response_class=HTMLResponse)
@router.get("/privacy.html", response_class=HTMLResponse, include_in_schema=False)
def privacy(request: Request) -> HTMLResponse:
    settings = get_settings()
    context = _base_context(
        request,
        title=f"{settings.newsletter_name} · Privacy",
        description="How The AI Brief handles subscriber data.",
        canonical=settings.site_url.rstrip("/") + "/privacy",
    )
    return TEMPLATES.TemplateResponse(request, "public/privacy.html", context)


@router.get("/robots.txt")
def robots() -> Response:
    settings = get_settings()
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /review\n"
        "Disallow: /account\n"
        "Disallow: /login\n"
        "Disallow: /mcp\n"
        "Disallow: /api/\n"
        f"Sitemap: {settings.site_url.rstrip('/')}/sitemap.xml\n"
    )
    return Response(body, media_type="text/plain; charset=utf-8")


@router.get("/sitemap.xml")
def sitemap() -> Response:
    settings = get_settings()
    base = settings.site_url.rstrip("/")
    rows = _issue_rows(5000)
    urls = [
        f"{base}/",
        f"{base}/archive",
        f"{base}/about",
        f"{base}/how",
        f"{base}/search",
        f"{base}/privacy",
    ]
    urls += [f"{base}/archive/{row['issue_date'].isoformat()}" for row in rows]
    entries = "".join(f"<url><loc>{escape(url)}</loc></url>" for url in urls)
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{entries}</urlset>"
    )
    return Response(body, media_type="application/xml; charset=utf-8")


def _rss_content(row: dict) -> str:
    parts = [f"<p>{escape(row['intro'])}</p>"]
    for story in _stories(row):
        parts.append(f"<h3>{escape(story['headline'])}</h3>")
        parts.append(f"<p>{escape(story['body'])}</p>")
        parts.append(f"<p><strong>Why it matters:</strong> {escape(story['why'])}</p>")
        parts.append(f"<p><strong>What to try:</strong> {escape(story['take'])}</p>")
        parts.append(
            f'<p><a href="{escape(story["source_url"])}">'
            f"Source: {escape(story['source_title'])}</a></p>"
        )
    return "".join(parts).replace("]]>", "]]&gt;")


@router.get("/rss.xml")
def rss() -> Response:
    settings = get_settings()
    base = settings.site_url.rstrip("/")
    rows = _issue_rows(30)
    items = []
    for row in rows:
        link = f"{base}/archive/{row['issue_date'].isoformat()}"
        published = row["sent_at"] or datetime.combine(
            row["issue_date"], time(12, 0), tzinfo=settings.tzinfo
        )
        items.append(
            "<item>"
            f"<title>{escape(row['subject'])}</title>"
            f"<link>{escape(link)}</link>"
            f'<guid isPermaLink="true">{escape(link)}</guid>'
            f"<pubDate>{format_datetime(published.astimezone(timezone.utc), usegmt=True)}</pubDate>"
            f"<description>{escape(row['preheader'])}</description>"
            f"<content:encoded><![CDATA[{_rss_content(row)}]]></content:encoded>"
            "</item>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        "<channel>"
        f"<title>{escape(settings.newsletter_name)}</title>"
        f"<link>{escape(base + '/')}</link>"
        "<description>AI news for software developers.</description>"
        "<language>en</language>"
        f"<lastBuildDate>{format_datetime(datetime.now(timezone.utc), usegmt=True)}</lastBuildDate>"
        f"{''.join(items)}</channel></rss>"
    )
    return Response(body, media_type="application/rss+xml; charset=utf-8")


@router.get("/feed.json")
def json_feed() -> Response:
    settings = get_settings()
    base = settings.site_url.rstrip("/")
    rows = _issue_rows(30)
    items = []
    for row in rows:
        link = f"{base}/archive/{row['issue_date'].isoformat()}"
        published = row["sent_at"] or datetime.combine(
            row["issue_date"], time(12, 0), tzinfo=settings.tzinfo
        )
        items.append(
            {
                "id": link,
                "url": link,
                "title": row["subject"],
                "summary": row["preheader"],
                "content_text": _issue_text(row),
                "content_html": _rss_content(row),
                "date_published": published.astimezone(timezone.utc).isoformat(),
                "tags": ["AI", "software development"],
            }
        )
    body = {
        "version": "https://jsonfeed.org/version/1.1",
        "title": settings.newsletter_name,
        "home_page_url": base + "/",
        "feed_url": base + "/feed.json",
        "description": "AI news for software developers, with sources and a human approval step.",
        "language": "en",
        "items": items,
    }
    return Response(
        json.dumps(body, ensure_ascii=False, indent=2),
        media_type="application/feed+json; charset=utf-8",
    )


@router.get("/llms.txt")
def llms_txt() -> Response:
    settings = get_settings()
    base = settings.site_url.rstrip("/")
    rows = _issue_rows(50)
    lines = [
        f"# {settings.newsletter_name}",
        "",
        "> An AI newsletter for software developers. Three or four stories, "
        "each with a short body, why it matters, what to try, and a source the "
        "agent actually opened. Every issue is approved by a human before it is sent.",
        "",
        "## Published issues",
        "",
    ]
    for row in rows:
        link = f"{base}/archive/{row['issue_date'].isoformat()}"
        lines.append(
            f"- [{row['issue_date'].isoformat()} — {row['subject']}]({link}): "
            f"{row['preheader']}"
        )
    if not rows:
        lines.append("- No published issues yet.")
    lines.extend(
        [
            "",
            "## Machine-readable",
            "",
            f"- [JSON Feed]({base}/feed.json)",
            f"- [RSS]({base}/rss.xml)",
            f"- [Sitemap]({base}/sitemap.xml)",
            f"- [Search API]({base}/api/search?q=agent)",
            f"- [Public MCP endpoint]({base}/mcp/public/)",
            "",
            "Every issue is available as Markdown and JSON by appending `.md` or "
            "`.json` to its archive URL.",
            "",
            "## Public MCP tools",
            "",
            "- `list_issues`: list published issues.",
            "- `get_issue`: read one published issue by date.",
            "- `search_issues`: search published issues.",
            "",
            f"Connect using Streamable HTTP at {base}/mcp/public/. The public "
            "endpoint is stateless and needs no authentication.",
            "",
            "## Contact",
            "",
            f"- Owner: {settings.owner_name}",
            f"- Email: {settings.from_email}",
            f"- Site: {base}/",
            "",
        ]
    )
    return Response("\n".join(lines), media_type="text/plain; charset=utf-8")
