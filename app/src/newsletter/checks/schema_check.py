from __future__ import annotations

from pydantic import ValidationError

from newsletter.models import Issue
from newsletter.urls import normalize_url


def validate_issue(data: dict) -> Issue:
    """Validate one issue and enforce cross-field rules."""
    issue = Issue.model_validate(data)

    ids = [story.id for story in issue.stories]
    if len(ids) != len(set(ids)):
        raise ValueError("stories[].id must be unique within an issue")

    urls = [normalize_url(str(story.source_url)) for story in issue.stories]
    if len(urls) != len(set(urls)):
        raise ValueError("stories[].source_url must be unique within an issue")

    return issue


def schema_errors(data: dict) -> list[str]:
    """Return human-readable errors; empty list means the draft is valid."""
    try:
        validate_issue(data)
    except ValidationError as exc:
        errors: list[str] = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error["loc"]) or "(root)"
            errors.append(f"{location}: {error['msg']}")
        return errors
    except ValueError as exc:
        return [str(exc)]
    return []
