from __future__ import annotations

import html
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import httpx

from newsletter.config import Settings
from newsletter.models import Issue

log = logging.getLogger(__name__)


def _paragraphs(text: str) -> str:
    escaped = html.escape(text)
    parts = [part.strip() for part in escaped.split("\n") if part.strip()]
    if not parts:
        return "<p></p>"
    return "".join(f"<p style='margin:0 0 14px'>{part}</p>" for part in parts)


def render_issue_fragment(
    issue: Issue,
    *,
    unsubscribe_url: str,
    site_url: str,
) -> str:
    """HTML fragment used both for test emails and listmonk campaigns."""
    stories_html = []
    for story in issue.stories:
        source_url = html.escape(str(story.source_url), quote=True)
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
            </section>
            """
        )

    return f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;font-size:16px;line-height:1.55;color:#222;max-width:640px;margin:0 auto">
      <p style="font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#666;margin:0 0 4px">
        The AI Brief for Developers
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
      <hr style="border:none;border-top:1px solid #e5e5e5;margin:26px 0">
      <p style="font-size:13px;color:#777;line-height:1.5">
        You are reading The AI Brief for Developers, a daily AI newsletter for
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


def _text_body(issue: Issue, unsubscribe_url: str) -> str:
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
    lines.append(f"Unsubscribe: {unsubscribe_url}")
    return "\n".join(lines).strip()


def send_smtp(
    settings: Settings,
    issue: Issue,
    *,
    to_email: str,
    kind: str,
) -> str:
    if not settings.smtp_host:
        raise RuntimeError("SMTP_HOST is not configured")
    if not to_email:
        raise RuntimeError("No recipient email configured")

    prefix = "[TEST] " if kind == "test" else "[Practice] "
    subject = prefix + issue.subject
    unsubscribe_url = f"{settings.site_url.rstrip('/')}/subscription"
    fragment = render_issue_fragment(
        issue,
        unsubscribe_url=unsubscribe_url,
        site_url=settings.site_url,
    )

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((settings.from_name, settings.from_email))
    message["To"] = to_email
    message["Message-ID"] = make_msgid(
        domain=settings.from_email.split("@")[-1] or "aibrief.dev"
    )
    message.set_content(_text_body(issue, unsubscribe_url))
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

    log.info("Sent %s email to %s", kind, to_email)
    return str(message["Message-ID"])


def _smtp_send(settings: Settings, message: EmailMessage) -> None:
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


def send_login_email(settings: Settings, *, to_email: str, link: str) -> str:
    """Send the passwordless sign-in link. Transactional, not a campaign."""
    if not settings.smtp_host:
        raise RuntimeError("SMTP_HOST is not configured")
    if not to_email:
        raise RuntimeError("No recipient email configured")

    subject = "Sign in to The AI Brief"
    text = (
        "Use this link to sign in to The AI Brief for Developers:\n\n"
        f"{link}\n\n"
        "The link expires in "
        f"{settings.login_link_ttl_minutes} minutes. "
        "If you did not request it, ignore this email."
    )
    escaped_link = html.escape(link, quote=True)
    html_body = f"""<!doctype html>
<html lang="en">
<body style="margin:0;padding:24px;background:#f6f6f4">
  <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;font-size:16px;line-height:1.55;color:#222;max-width:520px;margin:0 auto;background:#fff;padding:28px;border-radius:12px">
    <p style="font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:#666;margin:0 0 18px">The AI Brief for Developers</p>
    <h1 style="font-size:22px;margin:0 0 12px">Sign in</h1>
    <p style="margin:0 0 20px">Use the button below to open your account. The link expires in {settings.login_link_ttl_minutes} minutes.</p>
    <p style="margin:0 0 20px"><a href="{escaped_link}" style="display:inline-block;background:#1f6b4a;color:#fff;padding:12px 18px;border-radius:999px;text-decoration:none;font-weight:700">Sign in</a></p>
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
    log.info("Sent sign-in email to %s", to_email)
    return str(message["Message-ID"])


def _listmonk_auth(settings: Settings) -> tuple[str, str]:
    if not settings.listmonk_api_user or not settings.listmonk_api_token:
        raise RuntimeError("LISTMONK_API_USER and LISTMONK_API_TOKEN are required")
    return (settings.listmonk_api_user, settings.listmonk_api_token)


def _campaign_payload(settings: Settings, issue: Issue) -> dict:
    if not settings.listmonk_list_id:
        raise RuntimeError("LISTMONK_LIST_ID is not configured")
    fragment = render_issue_fragment(
        issue,
        # listmonk replaces this Go template expression per subscriber.
        unsubscribe_url="{{ UnsubscribeURL }}",
        site_url=settings.site_url,
    )
    return {
        "name": f"AI Brief {issue.issue_date.isoformat()}",
        "subject": issue.subject,
        "lists": [settings.listmonk_list_id],
        "from_email": formataddr((settings.from_name, settings.from_email)),
        "type": "regular",
        "content_type": "html",
        "body": fragment,
        "altbody": _text_body(issue, "{{ UnsubscribeURL }}"),
        "tags": ["ai-brief", issue.issue_date.isoformat()],
    }


def create_or_get_campaign(
    settings: Settings,
    issue: Issue,
    *,
    campaign_id: int | None = None,
) -> int:
    """Create the campaign or return the existing one, without starting it."""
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
                return campaign_id

        response = client.post(
            f"{base}/api/campaigns", json=_campaign_payload(settings, issue)
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"listmonk campaign create failed ({response.status_code}): "
                f"{response.text[:400]}"
            )
        return int(response.json()["data"]["id"])


def start_campaign(settings: Settings, campaign_id: int) -> int:
    """Start a campaign once. Safe to call again after a crash."""
    base = settings.listmonk_url.rstrip("/")
    auth = _listmonk_auth(settings)

    with httpx.Client(timeout=30, auth=auth) as client:
        detail = client.get(f"{base}/api/campaigns/{campaign_id}")
        if detail.status_code < 400:
            status = detail.json().get("data", {}).get("status")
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
