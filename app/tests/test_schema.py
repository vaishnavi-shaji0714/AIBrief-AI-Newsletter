from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from newsletter.checks.schema_check import schema_errors, validate_issue
from newsletter.config import Settings
from newsletter.pipeline import _fit_text, _normalise


def story(
    story_id: str = "openai-price-cut",
    url: str = "https://example.com/a",
    **overrides,
) -> dict:
    data = {
        "id": story_id,
        "headline": "OpenAI cuts the price of its small model",
        "body": "A body with enough detail to pass the length limit. " * 8,
        "why": "This matters because it lowers the cost of a workload many teams already run. " * 2,
        "take": "Benchmark one endpoint on the new model before changing the rest of the stack, and compare cost and latency on a real prompt.",
        "source_url": url,
        "source_title": "Pricing update",
    }
    data.update(overrides)
    return data


def issue(**overrides) -> dict:
    data = {
        "issue_date": date(2026, 12, 5).isoformat(),
        "subject": "OpenAI cuts prices; Hugging Face adds agent tooling",
        "preheader": "Two updates that change what a small team can build.",
        "intro": (
            "A short opening that says what changed today and why a developer "
            "should care. Two or three sentences, no hype, and a clear pointer "
            "to what to do next."
        ),
        "stories": [
            story("openai-price-cut", "https://example.com/openai"),
            story("hugging-face-agents", "https://example.com/hf"),
            story("github-models", "https://example.com/github"),
        ],
        "generated_at": datetime(2026, 12, 5, 5, 40, tzinfo=timezone.utc).isoformat(),
        "model": "provider/model",
    }
    data.update(overrides)
    return data


def test_valid_issue_passes() -> None:
    assert schema_errors(issue()) == []


def test_contract_round_trip_uses_model_alias() -> None:
    parsed = validate_issue(issue())
    payload = parsed.as_contract_dict()
    assert payload["model"] == "provider/model"
    assert len(payload["stories"]) == 3
    assert payload["stories"][0]["source_url"] == "https://example.com/openai"


@pytest.mark.parametrize("count", [2, 5])
def test_story_count_must_be_three_or_four(count: int) -> None:
    stories = [
        story(f"story-{index}", f"https://example.com/{index}")
        for index in range(count)
    ]
    errors = schema_errors(issue(stories=stories))
    assert any("stories" in error for error in errors)


def test_missing_take_is_rejected() -> None:
    bad = story()
    bad.pop("take")
    errors = schema_errors(issue(stories=[bad, story("b", "https://example.com/b"), story("c", "https://example.com/c")]))
    assert any("take" in error for error in errors)


def test_short_why_is_rejected() -> None:
    bad = story(why="Too short.")
    errors = schema_errors(issue(stories=[bad, story("b", "https://example.com/b"), story("c", "https://example.com/c")]))
    assert any("why" in error for error in errors)


def test_duplicate_story_ids_and_urls_are_rejected() -> None:
    stories = [
        story("same", "https://example.com/a"),
        story("same", "https://example.com/a"),
        story("third", "https://example.com/c"),
    ]
    errors = schema_errors(issue(stories=stories))
    assert any("unique" in error for error in errors)


def test_extra_field_is_rejected() -> None:
    bad = story(clickbait=True)
    errors = schema_errors(
        issue(stories=[bad, story("b", "https://example.com/b"), story("c", "https://example.com/c")])
    )
    assert any("clickbait" in error for error in errors)


def test_normalise_unwraps_a_repair_wrapper() -> None:
    normalised = _normalise(
        {"draft": {"subject": "A subject"}, "research": []},
        date(2026, 12, 7),
        Settings(llm_model="test-model"),
    )
    assert normalised["subject"] == "A subject"
    assert normalised["issue_date"] == "2026-12-07"


def test_fit_text_prefers_a_sentence_boundary() -> None:
    text = ("A sentence. " * 60).strip()
    fitted = _fit_text(text, 120)
    assert len(fitted) <= 120
    assert fitted.endswith(".")


def test_long_fields_are_trimmed_before_schema_check() -> None:
    normalised = _normalise(
        {
            "subject": "x" * 90,
            "preheader": "y" * 130,
            "intro": "z" * 600,
            "stories": [
                {
                    "id": "one",
                    "headline": "h" * 100,
                    "body": "b" * 950,
                    "why": "w" * 330,
                    "take": "t" * 250,
                    "source_url": "https://example.com/a",
                    "source_title": "s" * 150,
                }
            ],
        },
        date(2026, 12, 7),
        Settings(llm_model="test-model"),
    )
    assert len(normalised["subject"]) == 80
    assert len(normalised["preheader"]) == 120
    assert len(normalised["intro"]) == 500
    assert len(normalised["stories"][0]["why"]) == 320
