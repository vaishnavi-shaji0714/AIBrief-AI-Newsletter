from __future__ import annotations

import logging
import sys
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from newsletter import cli, pipeline
from newsletter.config import Settings
from newsletter.pipeline import ExistingIssueError


def _patch_cli(monkeypatch, settings: Settings) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "init_pool", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "close_pools", lambda: None)
    monkeypatch.setattr(
        cli,
        "send_approved",
        lambda *_args, **_kwargs: pytest.fail("draft command called send_approved"),
    )
    monkeypatch.setattr(
        cli,
        "refresh_delivery_status",
        lambda *_args, **_kwargs: pytest.fail(
            "draft command called refresh_delivery_status"
        ),
    )


@pytest.mark.parametrize("status", ["draft", "approved", "sent"])
def test_existing_issue_is_a_safe_cli_noop(
    monkeypatch, caplog, capsys, status
) -> None:
    _patch_cli(monkeypatch, Settings(_env_file=None))
    monkeypatch.setattr(sys, "argv", ["newsletter", "draft", "--date", "2026-06-10"])
    monkeypatch.setattr(
        cli,
        "find_existing_issue",
        lambda _issue_date: {"channel": "live", "status": status},
    )
    monkeypatch.setattr(
        cli, "collect", lambda: pytest.fail("existing issue should skip collection")
    )
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *args: pytest.fail("existing issue should skip generation"),
    )

    with caplog.at_level(logging.INFO):
        cli.main()

    assert "safe no-op" in caplog.text
    assert f"status={status}" in caplog.text
    assert (
        f"No-op: an existing {status} live issue for 2026-06-10 was preserved."
        in capsys.readouterr().out
    )


def test_draft_command_collects_and_generates_without_delivery(
    monkeypatch, caplog, capsys
) -> None:
    settings = Settings(_env_file=None)
    _patch_cli(monkeypatch, settings)
    monkeypatch.setattr(sys, "argv", ["newsletter", "draft", "--date", "2026-06-10"])
    monkeypatch.setattr(cli, "find_existing_issue", lambda _issue_date: None)
    monkeypatch.setattr(
        cli,
        "collect",
        lambda: [SimpleNamespace(error=None, inserted=4)],
    )
    dates: list[date] = []
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda issue_date: dates.append(issue_date) or "draft-id",
    )

    with caplog.at_level(logging.INFO):
        cli.main()

    assert dates == [date(2026, 6, 10)]
    assert "News collection complete feeds=1 failed=0 new_items=4" in caplog.text
    assert capsys.readouterr().out.strip() == "Draft created: draft-id"
    assert "send_approved" not in caplog.text


def test_draft_failure_is_nonzero_and_sanitized(monkeypatch, caplog) -> None:
    secret_dsn = "postgresql://newsletter:db-secret@db.example/newsletter"
    secret_key = "gsk_test-secret-value"
    settings = Settings(
        _env_file=None,
        database_url=secret_dsn,
        agent_database_url=secret_dsn,
        llm_api_key=secret_key,
    )
    _patch_cli(monkeypatch, settings)
    monkeypatch.setattr(sys, "argv", ["newsletter", "draft", "--date", "2026-06-10"])
    monkeypatch.setattr(
        cli,
        "find_existing_issue",
        lambda _issue_date: (_ for _ in ()).throw(
            RuntimeError(
                f"connection failed: {secret_dsn}; {secret_key}; "
                "https://private.example/path?token=hidden; reader@example.com"
            )
        ),
    )

    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 1
    assert "stage=duplicate check" in caplog.text
    for protected in ("db-secret", secret_key, "private.example", "reader@example.com"):
        assert protected not in caplog.text


def test_settings_uses_tz_environment_for_berlin_and_dst(monkeypatch) -> None:
    monkeypatch.delenv("NEWSLETTER_TZ", raising=False)
    monkeypatch.setenv("TZ", "Europe/Berlin")
    settings = Settings(_env_file=None)

    assert settings.tz == "Europe/Berlin"
    assert datetime(2026, 1, 1, 5, tzinfo=timezone.utc).astimezone(
        settings.tzinfo
    ).utcoffset().total_seconds() == 3600
    assert datetime(2026, 7, 1, 4, tzinfo=timezone.utc).astimezone(
        settings.tzinfo
    ).utcoffset().total_seconds() == 7200


def test_default_pipeline_date_uses_berlin_calendar_day(monkeypatch) -> None:
    settings = Settings(_env_file=None, NEWSLETTER_TZ="Europe/Berlin")
    utc_now = datetime(2026, 1, 1, 23, 30, tzinfo=timezone.utc)
    requested: list[date] = []
    monkeypatch.setattr(pipeline, "get_settings", lambda: settings)
    monkeypatch.setattr(
        pipeline, "_now", lambda configured: utc_now.astimezone(configured.tzinfo)
    )
    monkeypatch.setattr(
        pipeline,
        "find_existing_issue",
        lambda issue_date: requested.append(issue_date)
        or {"channel": "live", "status": "approved"},
    )

    with pytest.raises(ExistingIssueError):
        pipeline.run_pipeline()

    assert requested == [date(2026, 1, 2)]


def test_save_draft_lock_makes_successful_retry_a_noop(monkeypatch) -> None:
    state: dict[str, dict[str, str] | None] = {"existing": None}
    statements: list[str] = []

    class Cursor:
        def __init__(self) -> None:
            self.row = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def execute(self, query: str, _params=None) -> None:
            statements.append(query)
            if "pg_advisory_xact_lock" in query:
                return
            if "SELECT channel::text AS channel" in query:
                self.row = state["existing"]
                return
            if "INSERT INTO issues" in query:
                self.row = {"id": "created-draft-id"}
                state["existing"] = {"channel": "live", "status": "draft"}
                return
            raise AssertionError(f"Unexpected query: {query}")

        def fetchone(self):
            return self.row

        def executemany(self, query: str, rows) -> None:
            assert not rows

    cursor = Cursor()
    conn = SimpleNamespace(cursor=lambda: cursor)

    @contextmanager
    def fake_connection(name: str):
        assert name == "agent"
        yield conn

    monkeypatch.setattr(pipeline, "connection", fake_connection)
    settings = Settings(_env_file=None, NEWSLETTER_TZ="Europe/Berlin")
    issue = SimpleNamespace(
        issue_date=date(2026, 6, 10),
        subject="A sufficiently long synthetic subject",
        preheader="A sufficiently long preheader",
        intro="Synthetic issue introduction",
        model_name="test-model",
        generated_at=datetime(2026, 6, 10, tzinfo=ZoneInfo("Europe/Berlin")),
        as_contract_dict=lambda: {"stories": []},
    )

    assert pipeline.save_draft(issue, [], [], settings) == "created-draft-id"
    with pytest.raises(ExistingIssueError) as error:
        pipeline.save_draft(issue, [], [], settings)

    assert error.value.status == "draft"
    assert sum("INSERT INTO issues" in query for query in statements) == 1
    assert sum("pg_advisory_xact_lock" in query for query in statements) == 2


def test_daily_workflow_is_schedule_only_and_draft_only() -> None:
    workflow = (
        Path(__file__).parents[2] / ".github" / "workflows" / "daily-newsletter.yml"
    ).read_text(encoding="utf-8")

    assert "cron: '0 6 * * *'" in workflow
    assert "timezone: 'Europe/Berlin'" in workflow
    assert "workflow_dispatch:" in workflow
    assert "pull_request:" not in workflow
    assert "\n  push:" not in workflow
    assert "cancel-in-progress: false" in workflow
    assert "test ! -e .env" in workflow
    assert "permissions:\n  contents: read" in workflow
    assert "python -m newsletter.cli draft --date" in workflow
    assert "python -m newsletter.cli send" not in workflow
    assert "secrets.SMTP_" not in workflow
    assert "secrets.LISTMONK_" not in workflow
