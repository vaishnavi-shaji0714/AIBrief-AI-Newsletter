from __future__ import annotations

import html
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from urllib.parse import quote

import httpx

from newsletter.config import Settings
from newsletter.models import Issue, Story
from newsletter.sharing import (
    GITHUB_REPOSITORY_URL,
    home_url,
    is_public_url,
    public_issue_share_url,
    share_links,
    story_permalink,
)

log = logging.getLogger(__name__)

_EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def redact(text: str, email: str = "") -> str:
    """Keep full addresses out of logs and stored error text."""
    if email:
        text = text.replace(email, "[redacted]")
    return _EMAIL_IN_TEXT.sub("[redacted]", text)


def _paragraphs(text: str) -> str:
    escaped = html.escape(text)
    parts = [part.strip() for part in escaped.split("\n") if part.strip()]
    if not parts:
        return "<p></p>"
    return "".join(f"<p style='margin:0 0 14px'>{part}</p>" for part in parts)


def _share_pill(label: str, href: str) -> str:
    """One email-safe share link: inline styles, no images, no scripts."""
    return (
        f'<a href="{html.escape(href, quote=True)}" '
        'style="display:inline-block;margin:0 6px 8px 0;padding:8px 13px;'
        'border:1px solid #dcdcd8;border-radius:999px;background:#ffffff;'
        'color:#222222;font-size:13px;font-weight:600;text-decoration:none">'
        f"{label}</a>"
    )


def _share_section(links: dict[str, str], target: str) -> str:
    """Compact sharing block above the subscription/unsubscribe footer."""
    if not links:
        return ""
    pills = "".join(
        [
            _share_pill("Share on LinkedIn", links["linkedin"]),
            _share_pill("Share on X", links["x"]),
            _share_pill("Share on WhatsApp", links["whatsapp"]),
            _share_pill("Share via Email", links["email"]),
            _share_pill("Share on Reddit", links["reddit"]),
        ]
    )
    return f"""
    <div style="max-width:640px;margin:0 auto;padding:24px 0 6px;border-top:1px solid #e5e5e5">
      <p style="font-size:19px;font-weight:700;color:#111111;margin:0 0 6px">
        Enjoyed today&rsquo;s briefing?
      </p>
      <p style="font-size:14px;color:#555555;margin:0 0 16px">
        Share The AI Brief with your network and help others stay ahead of AI.
      </p>
      <p style="margin:0 0 14px">{pills}</p>
      <p style="font-size:13px;color:#777777;margin:0">
        <a href="{html.escape(target, quote=True)}" style="color:#777777">Read Online</a>
        &nbsp;&middot;&nbsp;
        <a href="{html.escape(GITHUB_REPOSITORY_URL, quote=True)}" style="color:#777777">View on GitHub</a>
      </p>
    </div>
    """


def _story_share_line(issue_target: str, story: Story) -> str:
    """One compact line per story, only when a real story anchor exists."""
    links = share_links(story_permalink(issue_target, story.id), story.headline)
    if not links:
        return ""
    parts = [
        f'<a href="{html.escape(links["x"], quote=True)}" style="color:#777777">X</a>',
        f'<a href="{html.escape(links["linkedin"], quote=True)}" style="color:#777777">LinkedIn</a>',
        f'<a href="{html.escape(links["whatsapp"], quote=True)}" style="color:#777777">WhatsApp</a>',
    ]
    return (
        '<p style="margin:8px 0 0;font-size:13px;color:#777777">'
        "Share this story: " + " &middot; ".join(parts) + "</p>"
    )


def render_issue_fragment(
    issue: Issue,
    *,
    unsubscribe_url: str,
    site_url: str,
    share_url: str | None = None,
) -> str:
    """HTML fragment used both for test emails and listmonk campaigns.

    ``share_url`` is the canonical public address of the published issue. When
    it is missing, private, or points at an unpublished issue, sharing falls
    back to the public homepage so no email ever contains a broken link.
    """
    fallback = home_url(site_url)
    issue_target = ""
    if share_url and is_public_url(str(share_url).strip()):
        issue_target = str(share_url).strip()
    target = issue_target or fallback
    links = share_links(target, issue.subject)
    share_html = _share_section(links, target)

    stories_html = []
    for story in issue.stories:
        source_url = html.escape(str(story.source_url), quote=True)
        story_share = (
            _story_share_line(issue_target, story) if issue_target else ""
        )
        stories_html.append(
            f"""
            <section style="margin:0 0 30px">
              <h2 style="font-size:20px;line-height:1.3;margin:0 0 10px;color:#111">
                {html.escape(story.headline)}
              </h2>
              {_paragraphs(story.body)}
              <h3 style="font-size:14px;letter-spacing:.06em;text-transform:uppercase;margin:18px 0 6px;color:#555">
                Why it matters
              </h3>
              {_paragraphs(story.why)}
              <h3 style="font-size:14px;letter-spacing:.06em;text-transform:uppercase;margin:18px 0 6px;color:#555">
                What you can take from this
              </h3>
              {_paragraphs(story.take)}
              <p style="margin:10px 0 0;font-size:14px">
                Source:
                <a href="{source_url}" style="color:#0b57d0">{html.escape(story.source_title)}</a>
              </p>
              {story_share}
            </section>
            """
        )

    return f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;font-size:16px;line-height:1.55;color:#222;max-width:640px;margin:0 auto">
      <p style="font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#666;margin:0 0 4px">
        The AI Brief
      </p>
      <p style="font-size:13px;color:#888;margin:0 0 24px">
        {issue.issue_date.strftime("%A, %d %B %Y")}
      </p>
      <h1 style="font-size:24px;line-height:1.25;margin:0 0 10px;color:#111">
        {html.escape(issue.subject)}
      </h1>
      <p style="font-size:15px;color:#555;margin:0 0 24px">
        {html.escape(issue.preheader)}
      </p>
      {_paragraphs(issue.intro)}
      <hr style="border:none;border-top:1px solid #e5e5e5;margin:26px 0">
      {''.join(stories_html)}
      {share_html}
      <p style="font-size:13px;color:#777;line-height:1.5">
        You are reading The AI Brief, an AI newsletter for
        people who build software.
        <a href="{site_url.rstrip('/')}/privacy.html" style="color:#777">Privacy</a>.
        <a href="{unsubscribe_url}" style="color:#777">Unsubscribe</a>.
      </p>
    </div>
    """


def render_email_document(fragment: str, subject: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{html.escape(subject)}</title>
</head>
<body style="margin:0;padding:24px;background:#f6f6f4">
  {fragment}
</body>
</html>"""


def _text_body(
    issue: Issue,
    unsubscribe_url: str,
    *,
    share_url: str | None = None,
    site_url: str = "",
) -> str:
    lines = [
        issue.subject,
        "",
        issue.preheader,
        "",
        issue.intro,
        "",
    ]
    for story in issue.stories:
        lines.extend(
            [
                "—",
                story.headline,
                "",
                story.body,
                "",
                "Why it matters",
                story.why,
                "",
                "What you can take from this",
                story.take,
                "",
                f"Source: {story.source_url}",
                "",
            ]
        )

    # Same safe-fallback rule as the HTML: share the published issue when we
    # have a public address for it, otherwise the homepage, otherwise nothing.
    target = ""
    if share_url and is_public_url(str(share_url).strip()):
        target = str(share_url).strip()
    elif site_url and is_public_url(home_url(site_url)):
        target = home_url(site_url)
    links = share_links(target, issue.subject) if target else {}
    if links:
        lines.extend(
            [
                "Enjoyed today's briefing?",
                "Share The AI Brief with your network and help others stay ahead of AI.",
                f"  LinkedIn: {links['linkedin']}",
                f"  X: {links['x']}",
                f"  WhatsApp: {links['whatsapp']}",
                f"  Email: {links['email']}",
                f"  Reddit: {links['reddit']}",
                f"  Read online: {target}",
                f"  GitHub: {GITHUB_REPOSITORY_URL}",
                "",
            ]
        )

    lines.append(f"Unsubscribe: {unsubscribe_url}")
    return "\n".join(lines).strip()


def send_smtp(
    settings: Settings,
    issue: Issue,
    *,
    to_email: str,
    kind: str,
    share_status: str | None = None,
) -> str:
    if not settings.smtp_host:
        raise RuntimeError("SMTP_HOST is not configured")
    if not to_email:
        raise RuntimeError("No recipient email configured")

    prefix = "[TEST] " if kind == "test" else "[Practice] "
    subject = prefix + issue.subject
    unsubscribe_url = f"{settings.site_url.rstrip('/')}/subscription"
    # Test mail is a rehearsal and may be for an unpublished draft, so it always
    # shares the public homepage. Practice mail only links an issue the public
    # site would actually serve (status checked by the caller).
    share_url = None
    if kind == "practice":
        share_url = public_issue_share_url(
            settings.site_url, issue.issue_date, share_status
        )
    fragment = render_issue_fragment(
        issue,
        unsubscribe_url=unsubscribe_url,
        site_url=settings.site_url,
        share_url=share_url,
    )

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((settings.from_name, settings.from_email))
    message["To"] = to_email
    message["Message-ID"] = make_msgid(
        domain=settings.from_email.split("@")[-1] or "aibrief.dev"
    )
    message.set_content(
        _text_body(
            issue,
            unsubscribe_url,
            share_url=share_url,
            site_url=settings.site_url,
        )
    )
    message.add_alternative(render_email_document(fragment, subject), subtype="html")

    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        smtp: smtplib.SMTP = smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, timeout=30, context=context
        )
    else:
        smtp = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30)
        smtp.starttls(context=context)
    try:
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)
    finally:
        try:
            smtp.quit()
        except smtplib.SMTPException:
            smtp.close()

    log.info("Sent %s email to %s", kind, redact(to_email))
    return str(message["Message-ID"])


def _smtp_send(
    settings: Settings, message: EmailMessage, *, timeout: int = 30
) -> None:
    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        smtp: smtplib.SMTP = smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, timeout=timeout, context=context
        )
    else:
        smtp = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=timeout)
        smtp.starttls(context=context)
    try:
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)
    finally:
        try:
            smtp.quit()
        except smtplib.SMTPException:
            smtp.close()


def send_login_code(settings: Settings, *, to_email: str, code: str) -> str:
    """Send the six-digit reader sign-in code. Transactional, not a campaign."""
    if not settings.smtp_host:
        raise RuntimeError("SMTP_HOST is not configured")
    if not to_email:
        raise RuntimeError("No recipient email configured")

    subject = "Your AI Brief sign-in code"
    text = (
        "Your sign-in code for The AI Brief is:\n\n"
        f"{code}\n\n"
        "It expires in "
        f"{settings.login_code_ttl_minutes} minutes. "
        "If you did not request it, ignore this email. Nothing changes."
    )
    escaped_code = html.escape(code)
    html_body = f"""<!doctype html>
<html lang="en">
<body style="margin:0;padding:24px;background:#f6f6f4">
  <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;font-size:16px;line-height:1.55;color:#222;max-width:520px;margin:0 auto;background:#fff;padding:28px;border-radius:12px">
    <p style="font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#666;margin:0 0 18px">The AI Brief</p>
    <h1 style="font-size:22px;margin:0 0 12px">Sign in</h1>
    <p style="margin:0 0 20px">Enter this code on the sign-in page. It expires in {settings.login_code_ttl_minutes} minutes.</p>
    <p style="font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:32px;font-weight:700;letter-spacing:.18em;margin:0 0 20px;color:#1f6b4a">{escaped_code}</p>
    <p style="font-size:13px;color:#777;margin:0">If you did not request this, ignore this email. Nothing changes.</p>
  </div>
</body>
</html>"""

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((settings.from_name, settings.from_email))
    message["To"] = to_email
    message["Message-ID"] = make_msgid(
        domain=settings.from_email.split("@")[-1] or "aibrief.dev"
    )
    message.set_content(text)
    message.add_alternative(html_body, subtype="html")
    _smtp_send(settings, message)
    log.info("Sent sign-in code to %s", redact(to_email))
    return str(message["Message-ID"])


def optin_url(settings: Settings, subscriber_uuid: str, list_uuid: str = "") -> str:
    """Public listmonk URL that confirms one double opt-in subscription."""
    url = f"{settings.listmonk_root}/subscription/optin/{subscriber_uuid}"
    if list_uuid:
        url = f"{url}?l={quote(list_uuid)}"
    return url


def send_optin_confirmation(
    settings: Settings,
    *,
    to_email: str,
    subscriber_uuid: str,
    list_uuid: str = "",
) -> str:
    """Send listmonk's double opt-in link from this app's Gmail SMTP.

    The subscription stays unconfirmed in listmonk until the reader clicks the
    link, so this only changes who delivers the confirmation email. It does not
    weaken double opt-in. Disable listmonk's own opt-in email first
    (app.send_optin_confirmation=false) to avoid sending two copies.
    """
    if not settings.smtp_host:
        raise RuntimeError("SMTP_HOST is not configured")
    if not to_email:
        raise RuntimeError("No recipient email configured")

    confirm_url = optin_url(settings, subscriber_uuid, list_uuid)
    escaped_url = html.escape(confirm_url, quote=True)
    subject = f"Confirm your subscription to {settings.newsletter_name}"
    text = (
        f"Confirm your subscription to {settings.newsletter_name}:\n\n"
        f"{confirm_url}\n\n"
        "If you did not ask for this, ignore this email. You will not be added "
        "to the list unless you click the link."
    )
    html_body = f"""<!doctype html>
<html lang="en">
<body style="margin:0;padding:24px;background:#f6f6f4">
  <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;font-size:16px;line-height:1.55;color:#222;max-width:520px;margin:0 auto;background:#fff;padding:28px;border-radius:12px">
    <p style="font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#666;margin:0 0 18px">{html.escape(settings.newsletter_name)}</p>
    <h1 style="font-size:22px;margin:0 0 12px">Confirm your subscription</h1>
    <p style="margin:0 0 20px">One click adds you to the list. Until then, nothing is sent.</p>
    <p style="margin:0 0 20px"><a href="{escaped_url}" style="display:inline-block;background:#1f6b4a;color:#fff;text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600">Confirm subscription</a></p>
    <p style="font-size:13px;color:#777;margin:0">If you did not ask for this, ignore this email. You will not be added to the list unless you click the link.</p>
  </div>
</body>
</html>"""

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((settings.from_name, settings.from_email))
    message["To"] = to_email
    message["Message-ID"] = make_msgid(
        domain=settings.from_email.split("@")[-1] or "aibrief.dev"
    )
    message.set_content(text)
    message.add_alternative(html_body, subtype="html")
    _smtp_send(settings, message, timeout=15)
    return str(message["Message-ID"])


def _listmonk_auth(settings: Settings) -> tuple[str, str]:
    if not settings.listmonk_api_user or not settings.listmonk_api_token:
        raise RuntimeError("LISTMONK_API_USER and LISTMONK_API_TOKEN are required")
    return (settings.listmonk_api_user, settings.listmonk_api_token)


def _campaign_payload(
    settings: Settings, issue: Issue, *, status: str | None = None
) -> dict:
    if not settings.listmonk_list_id:
        raise RuntimeError("LISTMONK_LIST_ID is not configured")
    # Only an issue the public site would actually serve gets an issue-specific
    # share link. Status matters as much as the date: a draft dated today is
    # still a 404 on the public archive.
    share_url = public_issue_share_url(
        settings.site_url, issue.issue_date, status
    )
    fragment = render_issue_fragment(
        issue,
        # listmonk replaces this Go template expression per subscriber.
        unsubscribe_url="{{ UnsubscribeURL }}",
        site_url=settings.site_url,
        share_url=share_url,
    )
    return {
        "name": f"AI Brief {issue.issue_date.isoformat()}",
        "subject": issue.subject,
        "lists": [settings.listmonk_list_id],
        "from_email": formataddr((settings.from_name, settings.from_email)),
        "type": "regular",
        "messenger": settings.listmonk_messenger,
        "content_type": "html",
        "body": fragment,
        "altbody": _text_body(
            issue,
            "{{ UnsubscribeURL }}",
            share_url=share_url,
            site_url=settings.site_url,
        ),
        "tags": ["ai-brief", issue.issue_date.isoformat()],
    }


def _campaign_list_ids(data: dict) -> set[int]:
    """Accept listmonk's list objects or bare IDs from any API version."""
    ids: set[int] = set()
    for item in data.get("lists") or []:
        if isinstance(item, dict):
            try:
                ids.add(int(item["id"]))
            except (KeyError, TypeError, ValueError):
                continue
        else:
            try:
                ids.add(int(item))
            except (TypeError, ValueError):
                continue
    return ids


def campaign_problem(settings: Settings, data: dict) -> str | None:
    """Return why an existing campaign must not be started, or None."""
    messenger = str(data.get("messenger") or "")
    if messenger != settings.listmonk_messenger:
        return (
            f"uses messenger '{messenger or '(unset)'}' instead of "
            f"'{settings.listmonk_messenger}'"
        )
    if settings.listmonk_list_id not in _campaign_list_ids(data):
        return f"does not target list {settings.listmonk_list_id}"
    return None


def create_or_get_campaign(
    settings: Settings,
    issue: Issue,
    *,
    campaign_id: int | None = None,
    status: str | None = None,
) -> int:
    """Create the campaign or return the existing one, without starting it.

    An existing draft is repaired when it targets the wrong messenger or list.
    A campaign that has already started is never rewritten; the caller gets an
    error instead of accidentally sending through the wrong messenger.
    """
    base = settings.listmonk_url.rstrip("/")
    auth = _listmonk_auth(settings)

    with httpx.Client(timeout=30, auth=auth) as client:
        if campaign_id is not None:
            detail = client.get(f"{base}/api/campaigns/{campaign_id}")
            if detail.status_code == 404:
                log.warning(
                    "Campaign %s no longer exists; creating a new one", campaign_id
                )
                campaign_id = None
            elif detail.status_code >= 400:
                raise RuntimeError(
                    f"listmonk campaign lookup failed ({detail.status_code}): "
                    f"{detail.text[:400]}"
                )
            else:
                data = detail.json().get("data", {})
                problem = campaign_problem(settings, data)
                if not problem:
                    return campaign_id
                if str(data.get("status") or "") == "draft":
                    log.warning(
                        "Campaign %s %s; updating the draft before sending",
                        campaign_id,
                        problem,
                    )
                    updated = client.put(
                        f"{base}/api/campaigns/{campaign_id}",
                        json=_campaign_payload(settings, issue, status=status),
                    )
                    if updated.status_code >= 400:
                        raise RuntimeError(
                            "listmonk campaign update failed "
                            f"({updated.status_code}): {updated.text[:400]}"
                        )
                    return campaign_id
                raise RuntimeError(
                    f"listmonk campaign {campaign_id} {problem}; refusing to start it"
                )

        response = client.post(
            f"{base}/api/campaigns",
            json=_campaign_payload(settings, issue, status=status),
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"listmonk campaign create failed ({response.status_code}): "
                f"{response.text[:400]}"
            )
        return int(response.json()["data"]["id"])


def campaign_summary(settings: Settings, campaign_id: int) -> dict | None:
    """Return a campaign's status, UUID, and recipient counts.

    listmonk reports a campaign ``finished`` once it has drained its queue,
    whether or not the messenger accepted each message. Callers must reconcile
    this with ``messenger_sends`` instead of trusting ``status`` alone.
    Returns None when the campaign no longer exists.
    """
    base = settings.listmonk_url.rstrip("/")
    auth = _listmonk_auth(settings)
    with httpx.Client(timeout=8, auth=auth) as client:
        response = client.get(f"{base}/api/campaigns/{campaign_id}")
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        raise RuntimeError(
            f"listmonk campaign lookup failed ({response.status_code}): "
            f"{response.text[:400]}"
        )
    data = response.json().get("data", {}) or {}

    def as_int(value: object) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    return {
        "status": str(data.get("status") or "") or None,
        "uuid": str(data.get("uuid") or "").strip() or None,
        "to_send": as_int(data.get("to_send")),
        "sent": as_int(data.get("sent")),
    }


def campaign_status(settings: Settings, campaign_id: int) -> str | None:
    """Return a listmonk campaign's status, or None if it no longer exists."""
    summary = campaign_summary(settings, campaign_id)
    return summary["status"] if summary else None


def start_campaign(settings: Settings, campaign_id: int) -> int:
    """Start a campaign once. Safe to call again after a crash."""
    base = settings.listmonk_url.rstrip("/")
    auth = _listmonk_auth(settings)

    with httpx.Client(timeout=30, auth=auth) as client:
        detail = client.get(f"{base}/api/campaigns/{campaign_id}")
        if detail.status_code < 400:
            data = detail.json().get("data", {})
            problem = campaign_problem(settings, data)
            if problem:
                raise RuntimeError(
                    f"listmonk campaign {campaign_id} {problem}; refusing to start it"
                )
            status = data.get("status")
            if status in {"running", "finished"}:
                return campaign_id

        response = client.put(
            f"{base}/api/campaigns/{campaign_id}/status",
            json={"status": "running"},
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"listmonk campaign start failed ({response.status_code}): "
                f"{response.text[:400]}"
            )
    log.info("Started listmonk campaign %s", campaign_id)
    return campaign_id
