from __future__ import annotations

import logging
from typing import Any

from newsletter.checks.link_check import OpenedPage, link_errors
from newsletter.checks.style_check import check_style, format_violations
from newsletter.config import Settings, get_settings
from newsletter.db import connection
from newsletter.mailer import (
    campaign_status,
    create_or_get_campaign,
    send_smtp,
    start_campaign,
)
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


def _send_practice_now(
    settings: Settings, conn, issue_id: str, row: dict
) -> str:
    """Send to the owner on the caller's connection.

    It must not open a second connection: the caller holds `FOR UPDATE` on the
    issue row, so a nested transaction would block on its own lock.
    """
    issue = issue_from_row(row)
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
        provider="smtp",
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


def _send_issue_row(settings: Settings, conn, row: dict) -> None:
    """Send one approved, unsent issue. The caller owns the transaction."""
    if row["channel"] == "practice":
        _send_practice_now(settings, conn, str(row["id"]), row)
        return

    issue = issue_from_row(row)
    campaign_id = create_or_get_campaign(
        settings,
        issue,
        campaign_id=row["listmonk_campaign_id"],
    )
    # Persist the campaign ID before starting so a crash between start and the
    # status update cannot create a second campaign.
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE issues SET listmonk_campaign_id = %s WHERE id = %s",
            (campaign_id, row["id"]),
        )
    conn.commit()

    start_campaign(settings, campaign_id)

    with conn.cursor() as cur:
        # Starting a campaign is not the same as delivering it. Marking the
        # issue 'sending' keeps the review page honest and prevents the send
        # path from opening a second campaign while listmonk drains its queue.
        # `refresh_delivery_status` promotes the row to 'sent' when listmonk
        # reports the campaign finished.
        cur.execute(
            """
            UPDATE issues
            SET status = 'sending', sent_at = NULL,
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


def refresh_delivery_status(
    *, issue_id: str | None = None, limit: int = 20
) -> list[str]:
    """Reconcile started listmonk campaigns with our own issue status.

    This is read-only against SMTP: it only reads listmonk's campaign status
    and updates our own row. It also repairs the crash window where listmonk
    started a campaign but the app died before writing ``sending``: an
    ``approved`` issue whose campaign is running becomes ``sending``, and one
    whose campaign is finished becomes ``sent``.

    A cancelled campaign keeps its ``sending`` status and records an error, so
    the owner sees the problem and no automatic retry can create a second
    campaign.
    """
    settings = get_settings()
    with connection("app") as conn:
        with conn.cursor() as cur:
            if issue_id:
                cur.execute(
                    """
                    SELECT id, status, listmonk_campaign_id
                    FROM issues
                    WHERE id = %s AND status IN ('approved', 'sending')
                      AND listmonk_campaign_id IS NOT NULL
                    """,
                    (issue_id,),
                )
            else:
                cur.execute(
                    """
                    SELECT id, status, listmonk_campaign_id
                    FROM issues
                    WHERE status IN ('approved', 'sending')
                      AND listmonk_campaign_id IS NOT NULL
                    ORDER BY approved_at NULLS LAST
                    LIMIT %s
                    """,
                    (limit,),
                )
            rows = cur.fetchall()

    completed: list[str] = []
    for row in rows:
        try:
            status = campaign_status(settings, int(row["listmonk_campaign_id"]))
        except Exception:
            # A failure here almost always means listmonk is unreachable or the
            # API credentials are wrong, so stop instead of waiting on the same
            # timeout once per issue. The review page must stay responsive.
            log.warning("Could not read listmonk status for issue %s", row["id"])
            break

        if status == "finished":
            with connection("app") as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE issues
                        SET status = 'sent', sent_at = now(), send_error = NULL
                        WHERE id = %s AND status IN ('approved', 'sending')
                        """,
                        (row["id"],),
                    )
            completed.append(str(row["id"]))
        elif status == "running" and row["status"] == "approved":
            # The campaign started but the app crashed before recording it.
            with connection("app") as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE issues
                        SET status = 'sending', sent_at = NULL, send_error = NULL
                        WHERE id = %s AND status = 'approved'
                        """,
                        (row["id"],),
                    )
        elif status in {"cancelled", "cancelling"} and row["status"] == "sending":
            with connection("app") as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE issues
                        SET send_error = %s
                        WHERE id = %s AND status = 'sending'
                        """,
                        (
                            "listmonk stopped the campaign before delivery "
                            "finished. Check listmonk before resending.",
                            row["id"],
                        ),
                    )
    return completed


def approve_issue(issue_id: str) -> dict[str, Any]:
    """Record the owner's approval and publish the issue.

    Approval is separate from sending: approving makes the issue visible on
    the public site and creates the approval row that the send path requires.
    The owner clicks Send when they want it emailed. There is no cut-off and
    no send window.
    """
    settings = get_settings()
    with connection("app") as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM issues WHERE id = %s FOR UPDATE", (issue_id,))
            row = cur.fetchone()
        if not row:
            raise ApprovalError("Issue not found")
        if row["status"] not in {"draft", "approved"}:
            raise ApprovalError(f"Issue is {row['status']}, not a draft")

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

    return {"status": "approved", "sent": False}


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
            provider="smtp",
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


def _approved_rows(
    conn, issue_id: str | None = None, *, retry_only: bool = False
) -> list[dict]:
    """Approved, unsent issues. The approval join is the send invariant.

    `FOR UPDATE OF i SKIP LOCKED` stops two requests (or two workers) from
    sending the same issue at the same time.
    """
    retry_clause = "AND i.send_error IS NOT NULL" if retry_only else ""
    with conn.cursor() as cur:
        if issue_id:
            cur.execute(
                f"""
                SELECT i.*
                FROM issues i
                JOIN approvals a ON a.issue_id = i.id
                WHERE i.status = 'approved' AND i.sent_at IS NULL
                  AND i.id = %s {retry_clause}
                FOR UPDATE OF i SKIP LOCKED
                """,
                (issue_id,),
            )
        else:
            cur.execute(
                f"""
                SELECT i.*
                FROM issues i
                JOIN approvals a ON a.issue_id = i.id
                WHERE i.status = 'approved' AND i.sent_at IS NULL
                  {retry_clause}
                ORDER BY i.issue_date
                FOR UPDATE OF i SKIP LOCKED
                """
            )
        return cur.fetchall()


def send_issue(issue_id: str) -> list[str]:
    """Email one approved issue now. Returns the IDs that were sent."""
    settings = get_settings()
    with connection("app") as conn:
        rows = _approved_rows(conn, issue_id)
        sent: list[str] = []
        for row in rows:
            try:
                _send_issue_row(settings, conn, row)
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


def send_approved(*, force: bool = False) -> list[str]:
    """Retry approved issues whose last send attempt failed.

    The scheduler calls this every few minutes. A fresh approval waits for the
    owner to click Send; only rows with a recorded `send_error` are retried
    automatically.
    """
    settings = get_settings()
    del force  # kept for CLI compatibility; there is no send window any more
    with connection("app") as conn:
        rows = _approved_rows(conn, retry_only=True)
        sent: list[str] = []
        for row in rows:
            try:
                _send_issue_row(settings, conn, row)
                sent.append(str(row["id"]))
            except Exception as exc:
                log.exception("Send failed for issue %s", row["id"])
                conn.rollback()
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE issues SET send_error = %s WHERE id = %s",
                        (str(exc)[:1000], row["id"]),
                    )
    return sent
