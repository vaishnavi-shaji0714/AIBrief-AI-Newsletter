from datetime import date

from newsletter.public_site import _read_minutes, _rss_content, format_date


def test_format_date_long_and_short() -> None:
    assert format_date(date(2026, 12, 3)) == "3 December 2026"
    assert format_date(date(2026, 12, 3), "short") == "3 Dec 2026"
    assert format_date("2026-01-09") == "9 January 2026"


def test_read_minutes_is_at_least_one() -> None:
    assert _read_minutes("short intro", []) == 1


def test_read_minutes_counts_all_story_text() -> None:
    intro = " ".join(["word"] * 220)
    stories = [
        {
            "body": " ".join(["word"] * 220),
            "why": " ".join(["word"] * 220),
            "take": " ".join(["word"] * 220),
        }
    ]
    assert _read_minutes(intro, stories) == 4


def test_rss_content_escapes_markup_and_cdata_end() -> None:
    row = {
        "intro": "Intro with <angle> brackets",
        "stories": [
            {
                "headline": "Headline",
                "body": "Body with a literal ]]> sequence",
                "why": "Why",
                "take": "Take",
                "source_url": "https://example.com/a?x=1&y=2",
                "source_title": "Example & Co",
            }
        ],
    }
    content = _rss_content(row)
    assert "<angle>" not in content
    assert "]]>" not in content
    assert "&amp;" in content
