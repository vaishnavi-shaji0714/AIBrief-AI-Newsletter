from __future__ import annotations

import argparse
import logging
import re
from datetime import date, datetime

from newsletter.collector import FeedResult, collect
from newsletter.config import Settings, get_settings
from newsletter.db import close_pools, init_pool
from newsletter.llm import LLMError, list_models
from newsletter.pipeline import (
    ExistingIssueError,
    find_existing_issue,
    run_pipeline,
)
from newsletter.sending import refresh_delivery_status, send_approved


def _sanitized_error(error: Exception, settings: Settings) -> str:
    message = str(error)
    for secret in (
        settings.database_url,
        settings.agent_database_url,
        settings.llm_api_key,
    ):
        if secret:
            message = message.replace(secret, "[redacted]")
    message = re.sub(
        r"(?i)\bpostgres(?:ql)?://[^\s\"'<>]+", "[database-url]", message
    )
    message = re.sub(r"(?i)\b(?:bearer|basic)\s+\S+", "[auth-redacted]", message)
    message = re.sub(
        r"(?i)\b(?:gsk|sk)[_-][A-Za-z0-9_-]{8,}\b", "[api-key]", message
    )
    message = re.sub(r"https?://[^\s\"'<>]+", "[url]", message)
    message = re.sub(
        r"\b[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+\b",
        "[email]",
        message,
    )
    return re.sub(r"\s+", " ", message).strip()[:240] or "(no detail)"


def _collection_summary(results: list[FeedResult]) -> tuple[int, int, int]:
    return (
        len(results),
        sum(result.error is not None for result in results),
        sum(result.inserted for result in results),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Brief pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("collect", help="Fetch RSS feeds into the database")
    sub.add_parser(
        "models", help="List model IDs available to LLM_API_KEY at LLM_BASE_URL"
    )
    draft = sub.add_parser("draft", help="Collect feeds and produce a draft")
    draft.add_argument(
        "--date", help="Issue date (YYYY-MM-DD), default configured timezone date"
    )
    send = sub.add_parser("send", help="Retry approved issues that have not sent")
    send.add_argument(
        "--force", action="store_true", help="Deprecated; sends are immediate now"
    )
    sub.add_parser(
        "sync", help="Refresh started campaigns and mark finished ones sent"
    )

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    settings = get_settings()
    if args.command == "models":
        try:
            models = list_models(settings.llm_base_url, settings.llm_api_key)
        except LLMError as exc:
            raise SystemExit(str(exc)) from exc
        for model in sorted(models, key=lambda row: str(row.get("id", ""))):
            model_id = model.get("id", "?")
            context = model.get("context_window")
            suffix = f"  ({context} ctx)" if context else ""
            print(f"{model_id}{suffix}")
        return

    stage = "database initialization"
    try:
        init_pool("app", settings.database_url)
        init_pool("agent", settings.agent_database_url)
        if args.command == "collect":
            for result in collect():
                print(
                    f"{result.feed_url}: {result.inserted} new"
                    + (f" ({result.error})" if result.error else "")
                )
        elif args.command == "draft":
            stage = "date calculation"
            issue_date = (
                date.fromisoformat(args.date)
                if args.date
                else datetime.now(settings.tzinfo).date()
            )

            stage = "duplicate check"
            existing = find_existing_issue(issue_date)
            if existing:
                raise ExistingIssueError(
                    issue_date,
                    existing["channel"],
                    existing["status"],
                )

            stage = "news collection"
            results = collect()
            feeds, failed, new_items = _collection_summary(results)
            logging.info(
                "News collection complete feeds=%d failed=%d new_items=%d",
                feeds,
                failed,
                new_items,
            )

            stage = "research and draft generation"
            issue_id = run_pipeline(issue_date)
            print(f"Draft created: {issue_id}")
        elif args.command == "send":
            sent = send_approved(force=args.force)
            print(f"Started {len(sent)} issue(s)")
        elif args.command == "sync":
            completed = refresh_delivery_status()
            print(f"Resolved {len(completed)} issue(s); check each status")
    except ExistingIssueError as exc:
        logging.info(
            "Existing issue detected; safe no-op issue_date=%s channel=%s status=%s",
            exc.issue_date,
            exc.channel,
            exc.status,
        )
        print(
            f"No-op: an existing {exc.status} {exc.channel} issue for "
            f"{exc.issue_date} was preserved."
        )
    except Exception as exc:
        if args.command != "draft":
            raise
        logging.error(
            "Draft generation failed stage=%s error_type=%s detail=%s",
            stage,
            type(exc).__name__,
            _sanitized_error(exc, settings),
        )
        raise SystemExit(1) from None
    finally:
        close_pools()


if __name__ == "__main__":
    main()
