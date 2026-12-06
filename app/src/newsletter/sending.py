from __future__ import annotations

import logging
from datetime import datetime, time
from typing import Any

from newsletter.checks.link_check import OpenedPage, link_errors
from newsletter.checks.style_check import check_style, format_violations
from newsletter.config import Settings, get_settings
from newsletter.db import connection
from newsletter.mailer import create_or_get_campaign, send_smtp, start_campaign
from newsletter.models import Issue

log = logging.getLogger(__name__)


class ApprovalError(RuntimeError):
    pass


def issue_from_row(row: dict[str, Any]) -> Issue:
    return Issue.model_validate(
        {
            "issue_date": row["issue_date"],
            "subject": row["subject"],
            "preheader": row["preheader"],
            "intro": row["intro"],
            "stories": row["stories"],
            "generated_at": row["generated_at"],
            "model": row["model"],
        }
    )


def load_issue(conn, issue_id: str) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM issues WHERE id = %s", (issue_id,))
        return cur.fetchone()


def load_opened_pages(conn, issue_id: str) -> list[OpenedPage]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT url, final_url, status_code FROM opened_pages WHERE issue_id = %s",
            (issue_id,),
        )
        return [
            OpenedPage(
                url=row["url"],
                final_url=row["final_url"],
                status_code=row["status_code"],
            )
            for row in cur.fetchall()
        ]


def approval_errors(conn, issue_id: str, issue: Issue) -> list[str]:
    errors = format_violations(check_style(issue))
    errors.extend(
        link_errors(
            issue,
            load_opened_pages(conn, issue_id),
            check_live=True,
        )
    )
    return errors


def _record_send(
    conn,
    issue_id: str,
    *,
    kind: str,
    recipient: str,
    provider: str,
    provider_ref: str | None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO send_log
                (issue_id, kind, recipient, provider, provider_ref)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (issue_id, kind, recipient, provider, provider_ref),
        )


def _send_practice_now(settings: Settings, issue_id: str, row: dict) -> str:
    issue = issue_from_row(row)
    with connection("app") as conn:
        message_id = send_smtp(
            settings,
            issue,
            to_email=settings.owner_email,
            kind="practice",
        )
        _record_send(
            conn,
            issue_id,
            kind="practice",
            recipient=settings.owner_email,
            provider="ses-smtp",
            provider_ref=message_id,
        )
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE issues
                SET status = 'sent', sent_at = now(), send_error = NULL
                WHERE id = %s
                """,
                (issue_id,),
            )
    return message_id


def approve_issue(issue_id: str) -> dict[str, Any]:
    settings = get_settings()
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM issues WHERE id = %s FOR UPDATE", (issue_id,))
            row = cur.fetchone()
        if not row:
            raise ApprovalError("Issue not found")
        if row["status"] not in {"draft", "approved"}:
            raise ApprovalError(f"Issue is {row['status']}, not a draft")

        now = datetime.now(settings.tzinfo)
        if row["status"] == "draft":
            if row["discard_at"] < now:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE issues SET status = 'discarded' WHERE id = %s",
                        (issue_id,),
                    )
                raise ApprovalError("Draft expired; it can no longer be approved")

            # The PRD has a 07:30 approval cut-off and a 07:45 discard job for
            # live issues. Practice issues skip this: they only go to the owner.
            if row["channel"] == "live":
                cutoff = datetime.combine(
                    row["issue_date"],
                    time(
                        settings.approval_cutoff_hour,
                        settings.approval_cutoff_minute,
                    ),
                    tzinfo=settings.tzinfo,
                )
                if now > cutoff:
                    raise ApprovalError(
                        "The approval cut-off for today's live issue has passed; "
                        "it can no longer be approved."
                    )

        issue = issue_from_row(row)
        errors = approval_errors(conn, issue_id, issue)
        if errors:
            raise ApprovalError("Cannot approve: " + "; ".join(errors[:8]))

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO approvals (issue_id, approved_by)
                VALUES (%s, %s)
                ON CONFLICT (issue_id) DO NOTHING
                """,
                (issue_id, settings.owner_name),
            )
            cur.execute(
                """
                UPDATE issues
                SET status = 'approved', approved_at = now(), send_error = NULL
                WHERE id = %s
                """,
                (issue_id,),
            )

    row = dict(row)
    row["status"] = "approved"
    result: dict[str, Any] = {"status": "approved", "sent": False}

    # Practice mode sends only to the owner, immediately.
    if row["channel"] == "practice":
        try:
            _send_practice_now(settings, issue_id, row)
            result.update(status="sent", sent=True)
        except Exception as exc:
            log.exception("Practice send failed")
            with connection("app") as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE issues SET send_error = %s WHERE id = %s",
                        (str(exc)[:1000], issue_id),
                    )
            result["send_error"] = str(exc)
    return result


def send_test(issue_id: str) -> str:
    settings = get_settings()
    with connection("app") as conn:
        row = load_issue(conn, issue_id)
        if not row:
            raise ApprovalError("Issue not found")
        issue = issue_from_row(row)
        message_id = send_smtp(
            settings,
            issue,
            to_email=settings.owner_email,
            kind="test",
        )
        _record_send(
            conn,
            issue_id,
            kind="test",
            recipient=settings.owner_email,
            provider="ses-smtp",
            provider_ref=message_id,
        )
    return message_id


def discard_issue(issue_id: str) -> bool:
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE issues SET status = 'discarded'
                WHERE id = %s AND status = 'draft'
                """,
                (issue_id,),
            )
            return cur.rowcount == 1


def withdraw_issue(issue_id: str) -> bool:
    """Cancel an approval before the send job has started the campaign."""
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE issues
                SET status = 'discarded', send_error = NULL
                WHERE id = %s AND status = 'approved' AND sent_at IS NULL
                """,
                (issue_id,),
            )
            return cur.rowcount == 1


def send_approved(*, force: bool = False) -> list[str]:
    """Send approved issues. Called every few minutes by the scheduler."""
    settings = get_settings()
    now = datetime.now(settings.tzinfo)
    if not force and now.hour < settings.send_hour:
        return []

    sent: list[str] = []
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT i.*
                FROM issues i
                JOIN approvals a ON a.issue_id = i.id
                WHERE i.status = 'approved' AND i.sent_at IS NULL
                ORDER BY i.issue_date
                """
            )
            rows = cur.fetchall()

        for row in rows:
            if (
                row["channel"] == "live"
                and not force
                and now.hour < settings.send_hour
            ):
                continue
            try:
                if row["channel"] == "practice":
                    _send_practice_now(settings, str(row["id"]), row)
                    sent.append(str(row["id"]))
                    continue

                issue = issue_from_row(row)
                campaign_id = create_or_get_campaign(
                    settings,
                    issue,
                    campaign_id=row["listmonk_campaign_id"],
                )
                # Persist the campaign ID before starting so a crash between
                # start and the status update cannot create a second campaign.
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE issues SET listmonk_campaign_id = %s WHERE id = %s",
                        (campaign_id, row["id"]),
                    )
                conn.commit()

                start_campaign(settings, campaign_id)

                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE issues
                        SET status = 'sent', sent_at = now(),
                            send_error = NULL, listmonk_campaign_id = %s
                        WHERE id = %s
                        """,
                        (campaign_id, row["id"]),
                    )
                    _record_send(
                        conn,
                        str(row["id"]),
                        kind="live",
                        recipient=f"list:{settings.listmonk_list_id}",
                        provider="listmonk",
                        provider_ref=str(campaign_id),
                    )
                sent.append(str(row["id"]))
            except Exception as exc:
                log.exception("Send failed for issue %s", row["id"])
                # Clear a failed transaction before writing the error.
                conn.rollback()
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE issues SET send_error = %s WHERE id = %s",
                        (str(exc)[:1000], row["id"]),
                    )
    return sent
