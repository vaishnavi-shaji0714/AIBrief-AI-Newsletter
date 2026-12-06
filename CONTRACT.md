# Issue contract

Every draft and every sent issue is one JSON document that satisfies this contract. The app enforces it with Pydantic (`app/src/newsletter/models.py`). If this file and the code disagree, the code wins and this file must be fixed.

## Shape

```json
{
  "issue_date": "2026-12-05",
  "subject": "OpenAI cuts model prices; Hugging Face adds agent tooling",
  "preheader": "Two platform updates that change what small teams can build this week.",
  "intro": "A short opening that says what changed today and why a developer should care. Two or three sentences, no hype.",
  "stories": [
    {
      "id": "openai-cheaper-model",
      "headline": "OpenAI cuts the price of its small model",
      "body": "What happened, in plain language. Facts only from the opened source page. No claims that are not in the excerpt log.",
      "why": "Why this matters to a developer building software: what it changes, who it affects, and what it makes cheaper or easier.",
      "take": "One concrete thing the reader can do this week.",
      "source_url": "https://openai.com/index/example",
      "source_title": "Example post title"
    }
  ],
  "generated_at": "2026-12-05T05:42:11+05:30",
  "model": "provider/model-name"
}
```

## Rules

| Field | Rule |
| --- | --- |
| `issue_date` | ISO date. One draft per date and channel. |
| `subject` | 20–80 characters. Concrete, no clickbait, no riddles. |
| `preheader` | 10–120 characters. Adds information; does not repeat the subject. |
| `intro` | 120–500 characters. |
| `stories` | Exactly 3 or 4 items. |
| `stories[].id` | Lowercase slug, 3–60 characters, `[a-z0-9-]`. Unique within the issue. |
| `stories[].headline` | 20–90 characters. |
| `stories[].body` | 350–900 characters. |
| `stories[].why` | 120–320 characters. Required. |
| `stories[].take` | 80–240 characters. Required. |
| `stories[].source_url` | Absolute `http` or `https` URL. Must appear in `opened_pages` for this issue. |
| `stories[].source_title` | 3–140 characters. |
| `generated_at` | ISO 8601 timestamp with time zone. |
| `model` | Provider and model identifier that produced the draft. |

## Code-enforced checks

1. **Schema** — all required fields present, correct types, length limits, 3–4 stories, unique IDs and source URLs.
2. **Opened pages** — `source_url` must match a URL the research step fetched for this issue. The log stores the requested URL, final URL after redirects, status, and a content hash.
3. **Links** — final check performs a live request; only 2xx responses pass. A page that was opened but no longer loads fails the draft.
4. **Style** — banned hype words, first-person pronouns, emoji, and definitions of terms the reader already knows are rejected before human review. The list lives in `app/src/newsletter/checks/style_check.py` and has pass/fail tests.
5. **Approval** — the send function refuses any issue whose status is not `approved` and whose approval row does not exist.

## Example of a failing draft

- Two stories: fails (needs 3–4).
- `take` missing: fails.
- `source_url` that was never opened: fails link provenance.
- "We think this is a game-changer 🚀": fails style (first person, banned word, emoji).
- "Artificial intelligence (AI) is changing software": fails style (explains a term the reader knows).
