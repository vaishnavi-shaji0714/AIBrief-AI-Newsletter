from __future__ import annotations

import re
from dataclasses import dataclass

from newsletter.models import Issue


@dataclass(frozen=True)
class StyleViolation:
    path: str
    message: str


# Hype and filler the reader has explicitly said they hate.
BANNED_WORDS = (
    "delve",
    "delves",
    "delving",
    "revolutionary",
    "game-changer",
    "game changer",
    "unleash",
    "unleashed",
    "unleashing",
    "cutting-edge",
    "cutting edge",
    "synergy",
    "synergies",
    "disrupt",
    "disruptive",
    "supercharge",
    "supercharged",
    "leverage",
    "leverages",
    "leveraging",
)

# First person, case-sensitive so "US regulators" is not flagged. The
# lookahead keeps technical "I/O" from being read as a pronoun.
FIRST_PERSON = re.compile(
    r"\b(?:I(?![/-])|we|us|our|ours|We|Our|Ours)\b"
)
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]"
)

# The reader already knows these terms. Explaining them is talking down.
KNOWN_TERM_DEFINITIONS = (
    re.compile(
        r"\b(?:artificial intelligence|machine learning|large language models?)\s*"
        r"\((?:AI|ML|LLMs?)\)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:AI|ML|LLMs?)\s*"
        r"\((?:artificial intelligence|machine learning|large language models?)\)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:API|RAG|GPU)\s*"
        r"\((?:application programming interface|retrieval[- ]augmented generation|"
        r"graphics processing unit)\)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:AI|LLM|API|RAG|GPU)\b[^.?!]{0,40}"
        r"\b(?:stands for|refers to|also known as)\b",
        re.IGNORECASE,
    ),
)

TONE_PATTERNS = (
    re.compile(r"\b(?:as you know|simply put|of course)\b", re.IGNORECASE),
    re.compile(r"\blet(?:'s| us)\b", re.IGNORECASE),
)


def _check_text(path: str, text: str) -> list[StyleViolation]:
    violations: list[StyleViolation] = []
    lowered = text.lower()

    for word in BANNED_WORDS:
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            violations.append(
                StyleViolation(path, f"banned hype word: '{word}'")
            )

    for match in FIRST_PERSON.finditer(text):
        violations.append(
            StyleViolation(path, f"first person: '{match.group(0)}'")
        )

    emoji = EMOJI.search(text)
    if emoji:
        violations.append(StyleViolation(path, f"emoji: '{emoji.group(0)}'"))

    for pattern in KNOWN_TERM_DEFINITIONS:
        match = pattern.search(text)
        if match:
            violations.append(
                StyleViolation(
                    path,
                    f"explains a term the reader already knows: '{match.group(0)}'",
                )
            )

    for pattern in TONE_PATTERNS:
        match = pattern.search(text)
        if match:
            violations.append(
                StyleViolation(path, f"condescending tone: '{match.group(0)}'")
            )

    return violations


def check_style(issue: Issue) -> list[StyleViolation]:
    fields: list[tuple[str, str]] = [
        ("subject", issue.subject),
        ("preheader", issue.preheader),
        ("intro", issue.intro),
    ]
    for index, story in enumerate(issue.stories):
        fields.extend(
            [
                (f"stories[{index}].headline", story.headline),
                (f"stories[{index}].body", story.body),
                (f"stories[{index}].why", story.why),
                (f"stories[{index}].take", story.take),
            ]
        )

    violations: list[StyleViolation] = []
    for path, text in fields:
        violations.extend(_check_text(path, text))
    return violations


def format_violations(violations: list[StyleViolation]) -> list[str]:
    return [f"{violation.path}: {violation.message}" for violation in violations]
