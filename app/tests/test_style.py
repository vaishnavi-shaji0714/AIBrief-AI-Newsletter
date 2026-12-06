from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from newsletter.checks.style_check import check_style, format_violations
from newsletter.models import Issue


def make_issue(
    story_overrides: dict[str, Any] | None = None,
    **issue_overrides: Any,
) -> Issue:
    story = {
        "id": "model-release",
        "headline": "A new small model ships with a lower price",
        "body": (
            "The release adds a smaller model to the existing API. The model is "
            "priced below the previous small tier and keeps the same context "
            "window. Teams can switch by changing one model identifier. The "
            "announcement links a benchmark table but does not publish latency "
            "numbers for every region. The company also published migration "
            "notes and a pricing table for the new tier. "
        ),
        "why": (
            "The cheaper tier changes the economics of a workload many teams "
            "already run, without a rewrite of the surrounding application."
        ),
        "take": (
            "Run one production prompt through the new model and compare cost "
            "and latency before you change the default."
        ),
        "source_url": "https://example.com/release",
        "source_title": "Small model release",
    }
    story.update(story_overrides or {})

    data: dict[str, Any] = {
        "issue_date": date(2026, 12, 5),
        "subject": "A smaller model ships at a lower price",
        "preheader": "One API change that lowers the cost of a common workload.",
        "intro": (
            "Today's brief covers a cheaper model tier and what it changes "
            "for teams running production prompts. One story, one action, "
            "and a source link. The goal is to decide quickly whether the "
            "new tier belongs in your stack."
        ),
        "stories": [
            story,
            dict(story, id="second", source_url="https://example.com/b"),
            dict(story, id="third", source_url="https://example.com/c"),
        ],
        "generated_at": datetime(2026, 12, 5, 5, 30, tzinfo=timezone.utc),
        "model": "provider/model",
    }
    data.update(issue_overrides)
    return Issue.model_validate(data)


def test_clean_issue_passes_style() -> None:
    assert check_style(make_issue()) == []


def test_banned_hype_word_is_flagged() -> None:
    body = make_issue().stories[0].body + " This is a game-changer for teams."
    violations = check_style(make_issue(story_overrides={"body": body}))
    assert any("game-changer" in v.message for v in violations)


def test_first_person_is_flagged_but_us_country_is_not() -> None:
    flagged = check_style(make_issue(intro=make_issue().intro + " We tested it."))
    assert any("first person" in v.message for v in flagged)

    clean = check_style(
        make_issue(intro=make_issue().intro + " US regulators published the rule.")
    )
    assert not any("first person" in v.message for v in clean)


def test_io_is_not_treated_as_first_person() -> None:
    clean = check_style(
        make_issue(intro=make_issue().intro + " Disk I/O is the bottleneck.")
    )
    assert not any("first person" in v.message for v in clean)


def test_emoji_is_flagged() -> None:
    take = make_issue().stories[0].take + " 🚀"
    violations = check_style(make_issue(story_overrides={"take": take}))
    assert any("emoji" in v.message for v in violations)


def test_explaining_known_term_is_flagged() -> None:
    violations = check_style(
        make_issue(
            intro=make_issue().intro
            + " Artificial intelligence (AI) is changing software."
        )
    )
    assert any("already knows" in v.message for v in violations)


def test_condescending_tone_is_flagged() -> None:
    violations = check_style(
        make_issue(intro=make_issue().intro + " Simply put, it is faster.")
    )
    assert any("condescending" in v.message for v in violations)


def test_format_violations_includes_paths() -> None:
    violations = check_style(make_issue(intro=make_issue().intro + " We did it."))
    formatted = format_violations(violations)
    assert any(item.startswith("intro:") for item in formatted)
