from __future__ import annotations

from datetime import date, datetime, timezone

import newsletter.sending as sending
from newsletter.config import Settings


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
            self._rows = list(self.conn.select_rows)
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
    def __init__(self, select_rows=None):
        self.select_rows = select_rows or []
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
        "id": "00000000-0000-4000-8000-000000000001",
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


def test_refresh_marks_finished_campaign_sent(monkeypatch) -> None:
    conn = FakeConn(
        select_rows=[
            {
                "id": "00000000-0000-4000-8000-000000000001",
                "status": "sending",
                "listmonk_campaign_id": 42,
            }
        ]
    )
    monkeypatch.setattr(sending, "connection", lambda *a, **k: conn)
    monkeypatch.setattr(sending, "get_settings", settings)
    monkeypatch.setattr(sending, "campaign_status", lambda *a, **k: "finished")

    completed = sending.refresh_delivery_status()

    assert completed == ["00000000-0000-4000-8000-000000000001"]
    assert any(
        "SET status = 'sent'" in sql and "sent_at = now()" in sql
        for sql in conn.statements
    )


def test_refresh_repairs_crash_window_where_campaign_started(monkeypatch) -> None:
    conn = FakeConn(
        select_rows=[
            {
                "id": "00000000-0000-4000-8000-000000000001",
                "status": "approved",
                "listmonk_campaign_id": 42,
            }
        ]
    )
    monkeypatch.setattr(sending, "connection", lambda *a, **k: conn)
    monkeypatch.setattr(sending, "get_settings", settings)
    monkeypatch.setattr(sending, "campaign_status", lambda *a, **k: "running")

    completed = sending.refresh_delivery_status()

    assert completed == []
    assert any("SET status = 'sending'" in sql for sql in conn.statements)


def test_refresh_keeps_cancelled_campaign_visible(monkeypatch) -> None:
    conn = FakeConn(
        select_rows=[
            {
                "id": "00000000-0000-4000-8000-000000000001",
                "status": "sending",
                "listmonk_campaign_id": 42,
            }
        ]
    )
    monkeypatch.setattr(sending, "connection", lambda *a, **k: conn)
    monkeypatch.setattr(sending, "get_settings", settings)
    monkeypatch.setattr(sending, "campaign_status", lambda *a, **k: "cancelled")

    completed = sending.refresh_delivery_status()

    assert completed == []
    assert any("send_error = %s" in sql for sql in conn.statements)
