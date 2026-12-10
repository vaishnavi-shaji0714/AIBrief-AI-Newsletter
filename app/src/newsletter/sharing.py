"""Public social-sharing URL construction.

Every link built here is a *public* URL: the canonical site address only. The
review pages, login and account routes, API paths, session tokens and
personalised unsubscribe links are rejected outright, so a share control can
never leak a private or subscriber-specific address.

The same helpers are used by the website templates and by the HTML/plain-text
newsletter, so both surfaces share one definition and one set of tests.
"""

from __future__ import annotations

import ipaddress
from datetime import date
from urllib.parse import parse_qsl, quote, urlsplit

# Project repository. This is a plain project link, never a sharing endpoint.
GITHUB_REPOSITORY_URL = (
    "https://github.com/vaishnavi-shaji0714/AIBrief-AI-Newsletter"
)

# The only issue statuses the public site serves. This mirrors the SQL in
# ``public_site`` (which imports this constant), so a share link can never
# point at an issue a reader cannot open.
PUBLIC_ISSUE_STATUSES = frozenset({"approved", "sending", "sent"})

# Paths that must never be turned into a share link.
_PRIVATE_PREFIXES = ("/review", "/login", "/account", "/mcp", "/api", "/admin")
# Hosts that only exist on the developer machine.
_LOCAL_HOSTS = frozenset(
    {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"}
)
# Query keys that carry tokens, subscriber identifiers, or unwrap links.
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "token",
        "access_token",
        "id_token",
        "refresh_token",
        "session",
        "sessionid",
        "sid",
        "key",
        "api_key",
        "apikey",
        "secret",
        "signature",
        "sig",
        "auth",
        "password",
        "pwd",
        "email",
        "e",
        "s",
        "uuid",
        "subscriber",
        "subscriber_uuid",
        "unsubscribe",
    }
)


def encode(value: str) -> str:
    """Percent-encode for use inside a query string."""
    return quote(str(value or ""), safe="")


def _is_private_host(host: str) -> bool:
    """Reject loopback, link-local, and RFC1918 / ULA addresses."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
    )


def _has_sensitive_query(query: str) -> bool:
    """True when the query string smells like a token or subscriber handle."""
    if not query:
        return False
    for key, value in parse_qsl(query, keep_blank_values=True):
        if key.lower() in _SENSITIVE_QUERY_KEYS:
            return True
        candidate = value.strip()
        if "@" in candidate and "." in candidate.split("@")[-1]:
            return True  # an email address
        if len(candidate) >= 32 and candidate.isalnum():
            return True  # a token-shaped opaque value
    return False


def is_public_url(url: str) -> bool:
    """True only for an http(s) URL on a real public host and public path.

    Rejects localhost, private/link-local addresses, embedded credentials,
    private routes, and query strings that carry tokens or subscriber data.
    """
    raw = str(url or "").strip()
    if not raw:
        return False
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return False
    # ``https://token@host/...`` would leak whatever sits before the @.
    if parts.username or parts.password:
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return False
    if host in _LOCAL_HOSTS or host.endswith(".local"):
        return False
    if _is_private_host(host):
        return False
    path = parts.path or "/"
    if any(path == item or path.startswith(item + "/") for item in _PRIVATE_PREFIXES):
        return False
    if _has_sensitive_query(parts.query):
        return False
    return True


def share_links(url: str, text: str) -> dict[str, str]:
    """Return network-specific intent URLs for one public link.

    Returns an empty dict when ``url`` is not public, which callers treat as
    "do not offer sharing for this target".
    """
    target = str(url or "").strip()
    if not is_public_url(target):
        return {}
    title = str(text or "").strip() or "The AI Brief"
    encoded_url = encode(target)
    encoded_title = encode(title)
    return {
        "linkedin": (
            "https://www.linkedin.com/sharing/share-offsite/?url=" + encoded_url
        ),
        "x": (
            "https://x.com/intent/post?text="
            + encoded_title
            + "&url="
            + encoded_url
        ),
        "whatsapp": "https://wa.me/?text=" + encode(f"{title} {target}"),
        "reddit": (
            "https://www.reddit.com/submit?url="
            + encoded_url
            + "&title="
            + encoded_title
        ),
        "email": "mailto:?subject=" + encoded_title + "&body=" + encode(
            f"{title} {target}"
        ),
    }


def story_permalink(canonical: str, story_id: str) -> str:
    """Public anchor for one story, or the issue URL when there is no anchor."""
    base = str(canonical or "").strip()
    anchor = str(story_id or "").strip().lower()
    if not anchor or not all(char.isalnum() or char == "-" for char in anchor):
        return base
    return f"{base}#{anchor}"


def published_issue_url(site_url: str, issue_date: str) -> str:
    """Canonical archive URL for an already-published issue date."""
    return f"{str(site_url).rstrip('/')}/archive/{issue_date}"


def public_issue_share_url(
    site_url: str,
    issue_date: date,
    status: str | None,
    *,
    today: date | None = None,
) -> str | None:
    """Canonical archive URL only when the public site would actually serve it.

    The public routes require both a published status and a non-future date
    (``public_site`` filters on ``PUBLIC_ISSUE_STATUSES`` and
    ``issue_date <= CURRENT_DATE``). A date check alone is not enough: a draft
    or discarded issue dated for today still 404s.
    """
    if str(status or "").lower() not in PUBLIC_ISSUE_STATUSES:
        return None
    if issue_date > (today or date.today()):
        return None
    return published_issue_url(site_url, issue_date.isoformat())


def home_url(site_url: str) -> str:
    """Safe fallback target: the public homepage."""
    return f"{str(site_url).rstrip('/')}/"
