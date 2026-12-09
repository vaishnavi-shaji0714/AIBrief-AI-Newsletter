from __future__ import annotations

import argparse
import logging
from datetime import date

from newsletter.collector import collect
from newsletter.config import get_settings
from newsletter.db import close_pools, init_pool
from newsletter.llm import LLMError, list_models
from newsletter.pipeline import run_pipeline
from newsletter.sending import refresh_delivery_status, send_approved


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Brief pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("collect", help="Fetch RSS feeds into the database")
    sub.add_parser(
        "models", help="List model IDs available to LLM_API_KEY at LLM_BASE_URL"
    )
    draft = sub.add_parser("draft", help="Collect feeds and produce a draft")
    draft.add_argument("--date", help="Issue date (YYYY-MM-DD), default today")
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

    init_pool("app", settings.database_url)
    init_pool("agent", settings.agent_database_url)
    try:
        if args.command == "collect":
            for result in collect():
                print(
                    f"{result.feed_url}: {result.inserted} new"
                    + (f" ({result.error})" if result.error else "")
                )
        elif args.command == "draft":
            for result in collect():
                print(f"{result.feed_url}: {result.inserted} new")
            issue_date = date.fromisoformat(args.date) if args.date else None
            issue_id = run_pipeline(issue_date)
            print(f"Draft created: {issue_id}")
        elif args.command == "send":
            sent = send_approved(force=args.force)
            print(f"Started {len(sent)} issue(s)")
        elif args.command == "sync":
            completed = refresh_delivery_status()
            print(f"Resolved {len(completed)} issue(s); check each status")
    finally:
        close_pools()


if __name__ == "__main__":
    main()
