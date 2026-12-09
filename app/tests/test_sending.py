from __future__ import annotations

from datetime import date, datetime, timezone

import newsletter.sending as sending
from newsletter.config import Settings

ISSUE_ID = "00000000-0000-4000-8000-000000000001"
CAMP_UUID = "6e09a0a7-7f5c-4aea-995c-341af8b5f545"


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        normalised = " ".join(str(sql).split())
        self.conn.statements.append(normalised)
        self.conn.params.append(params)
        if normalised.startswith("SELECT id, status, listmonk_campaign_id"):
            self._rows = list(self.conn.issue_rows)
        elif "FROM messenger_sends" in normalised:
            self._rows = [dict(self.conn.ledger_row)]
        else:
            self._rows = []

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    @property
    def rowcount(self):
        return 1


class FakeConn:
    def __init__(self, issue_rows=None, ledger_row=None):
        self.issue_rows = issue_rows or []
        self.ledger_row = ledger_row or {"sent": 0, "failed": 0, "pending": 0}
        self.statements = []
        self.params = []

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def settings() -> Settings:
    return Settings(
        from_email="vaishnavi@aibrief.dev",
        from_name="Vaishnavi Thekkekkara",
        listmonk_list_id=1,
        listmonk_messenger="aibrief-email",
    )


def issue_row() -> dict:
    story = {
        "id": "model-release",
        "headline": "A new small model ships at a lower price",
        "body": "b" * 400,
        "why": "w" * 150,
        "take": "t" * 100,
        "source_url": "https://example.com/release",
        "source_title": "Small model release",
    }
    return {
        "id": ISSUE_ID,
        "channel": "live",
        "issue_date": date(2026, 12, 9),
        "subject": "A smaller model ships at a lower price",
        "preheader": "One API change that lowers the cost of a workload.",
        "intro": "i" * 150,
        "stories": [story, dict(story, id="second"), dict(story, id="third")],
        "generated_at": datetime(2026, 12, 9, 5, 30, tzinfo=timezone.utc),
        "model": "provider/model",
        "listmonk_campaign_id": None,
    }


def refresh_row(status: str = "sending") -> dict:
    return {"id": ISSUE_ID, "status": status, "listmonk_campaign_id": 42}


def summary(
    *, status="finished", uuid=CAMP_UUID, to_send=2, sent=None
) -> dict:
    return {
        "status": status,
        "uuid": uuid,
        "to_send": to_send,
        "sent": sent,
    }


def install(monkeypatch, *, row, ledger, campaign):
    conn = FakeConn(issue_rows=[row], ledger_row=ledger)
    monkeypatch.setattr(sending, "connection", lambda *a, **k: conn)
    monkeypatch.setattr(sending, "get_settings", settings)
    monkeypatch.setattr(
        sending, "campaign_summary", lambda *a, **k: campaign
    )
    return conn


def last_update(conn: FakeConn):
    for sql, params in reversed(list(zip(conn.statements, conn.params))):
        if sql.startswith("UPDATE issues"):
            return sql, params
    return None, None


def test_live_send_marks_sending_not_sent(monkeypatch) -> None:
    conn = FakeConn()
    monkeypatch.setattr(sending, "create_or_get_campaign", lambda *a, **k: 42)
    monkeypatch.setattr(sending, "start_campaign", lambda *a, **k: 42)

    sending._send_issue_row(settings(), conn, issue_row())

    assert any("status = 'sending'" in sql for sql in conn.statements)
    assert not any("SET status = 'sent'" in sql for sql in conn.statements)
    assert any("INSERT INTO send_log" in sql for sql in conn.statements)


def test_practice_send_only_emails_the_owner(monkeypatch) -> None:
    conn = FakeConn()
    calls = []
    monkeypatch.setattr(
        sending,
        "send_smtp",
        lambda s, issue, **kwargs: calls.append(kwargs) or "<practice@id>",
    )
    monkeypatch.setattr(
        sending,
        "create_or_get_campaign",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("live path used")),
    )

    sending._send_issue_row(
        settings(), conn, dict(issue_row(), channel="practice")
    )

    assert calls and calls[0]["to_email"] == settings().owner_email
    assert calls[0]["kind"] == "practice"
    assert any("SET status = 'sent'" in sql for sql in conn.statements)
    assert any("INSERT INTO send_log" in sql for sql in conn.statements)


def test_finished_campaign_with_all_recipients_delivered_is_sent(
    monkeypatch,
) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 2, "failed": 0, "pending": 0},
        campaign=summary(),
    )

    completed = sending.refresh_delivery_status()

    assert completed == [ISSUE_ID]
    sql, _ = last_update(conn)
    assert "SET status = 'sent'" in sql and "sent_at = now()" in sql


def test_finished_campaign_with_zero_deliveries_is_failed_not_sent(
    monkeypatch,
) -> None:
    # Production regression: listmonk says finished after two 422s, so there
    # are no messenger_sends rows at all.
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 0, "failed": 0, "pending": 0},
        campaign=summary(),
    )

    completed = sending.refresh_delivery_status()

    assert completed == [ISSUE_ID]
    sql, params = last_update(conn)
    assert "SET status = 'sent'" not in sql
    assert params[0] == "failed"
    assert "0 of 2 recipients" in params[1]


def test_finished_campaign_with_partial_delivery_is_partial(
    monkeypatch,
) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 1, "failed": 1, "pending": 0},
        campaign=summary(),
    )

    completed = sending.refresh_delivery_status()

    assert completed == [ISSUE_ID]
    sql, params = last_update(conn)
    assert params[0] == "partial"
    assert "1 of 2 recipients" in params[1]


def test_finished_campaign_reports_consent_skip_separately(monkeypatch) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 1, "failed": 0, "skipped": 1, "pending": 0},
        campaign=summary(),
    )

    completed = sending.refresh_delivery_status()

    assert completed == [ISSUE_ID]
    sql, params = last_update(conn)
    assert params[0] == "partial"
    assert "1 intentionally skipped for consent or eligibility" in params[1]
    assert "delivery error" not in params[1]


def test_finished_campaign_with_only_consent_skips_is_skipped(monkeypatch) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 0, "failed": 0, "skipped": 2, "pending": 0},
        campaign=summary(),
    )

    completed = sending.refresh_delivery_status()

    assert completed == [ISSUE_ID]
    _, params = last_update(conn)
    assert params[0] == "skipped"
    assert "all 2 expected recipients were skipped" in params[1]


def test_finished_campaign_with_a_pending_send_stays_unknown(
    monkeypatch,
) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 1, "failed": 0, "pending": 1},
        campaign=summary(),
    )

    completed = sending.refresh_delivery_status()

    assert completed == [ISSUE_ID]
    sql, params = last_update(conn)
    assert "SET status = 'sent'" not in sql
    assert "status = 'sending'" in sql
    assert "no recorded result" in params[0]


def test_finished_campaign_without_expected_count_stays_unknown(
    monkeypatch,
) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 0, "failed": 0, "pending": 0},
        campaign=summary(to_send=None),
    )

    completed = sending.refresh_delivery_status()

    assert completed == [ISSUE_ID]
    sql, params = last_update(conn)
    assert "SET status = 'sent'" not in sql
    assert "did not return an expected recipient count" in params[0]


def test_finished_campaign_with_zero_expected_recipients_is_failed(
    monkeypatch,
) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 0, "failed": 0, "pending": 0},
        campaign=summary(to_send=0),
    )

    completed = sending.refresh_delivery_status()

    assert completed == [ISSUE_ID]
    sql, params = last_update(conn)
    assert "SET status = 'sent'" not in sql
    assert params[0] == "failed"
    assert "zero expected recipients" in params[1]


def test_finished_campaign_without_uuid_stays_unknown(monkeypatch) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 2, "failed": 0, "pending": 0},
        campaign=summary(uuid=None),
    )

    completed = sending.refresh_delivery_status()

    assert completed == []
    sql, params = last_update(conn)
    assert "SET status = 'sent'" not in sql
    assert "did not return a campaign UUID" in params[0]


def test_refresh_repairs_crash_window_where_campaign_started(monkeypatch) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row("approved"),
        ledger={"sent": 0, "failed": 0, "pending": 0},
        campaign=summary(status="running"),
    )

    completed = sending.refresh_delivery_status()

    assert completed == []
    assert any("SET status = 'sending'" in sql for sql in conn.statements)


def test_refresh_keeps_cancelled_campaign_visible(monkeypatch) -> None:
    conn = install(
        monkeypatch,
        row=refresh_row(),
        ledger={"sent": 0, "failed": 0, "pending": 0},
        campaign=summary(status="cancelled"),
    )

    completed = sending.refresh_delivery_status()

    assert completed == []
    assert any("send_error = %s" in sql for sql in conn.statements)
