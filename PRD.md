# PRD — The AI Brief for Developers

**Product:** Agent-written AI newsletter with human approval
**Owner:** Vaishnavi Thekkekkara
**Topic:** Artificial Intelligence (AI), with a developer's lens
**Status:** v2 — implemented, pending production credentials and deployment
**Target launch:** Day 7 (10 December 2026)
**Based on:** Agentic IDE lecture (technic.dev)

---

## 1. Overview

The AI Brief for Developers sends one short email when a new issue is ready about what changed in AI and what it means for people who build software. AI agents collect news, pick stories, research the sources, write a draft, and critique it. Vaishnavi reads every draft and approves it before anything is sent. There is no fixed send hour and no approval deadline.

Rules that matter are enforced by code, not only requested in prompts:

- A draft that fails the schema, style, or link check cannot be approved.
- Only pages an agent actually opened may be cited.
- There is exactly one send path, and it starts with the approval button.
- The mailing tool's admin screen is never exposed publicly.

## 2. Problem and goals

### Problem

A software developer has too much AI news to follow and no time to filter it. Existing sources are either too long, too shallow, or do not show where claims come from.

### Goals

- Deliver one issue at a time that takes about four minutes to read.
- Cover three or four stories per issue, each with **Why it matters** and **What you can take from this**.
- Link every claim to a source an agent actually opened.
- Keep a human on the send button: nothing goes out without approval.
- Launch with real, confirmed (double opt-in) subscribers within 7 days.

### Non-goals (first version)

- Semantic search, extra reviewer agents, social posts, analytics.
- Sign-up with Google or GitHub.
- Fully automatic sending.
- Multi-agent newsroom with ten roles.

## 3. Target reader

**One-sentence reader:** A software developer who wants to know what changed in AI, why it matters for building software, and what to try next — without research-paper jargon or hype.

- **What they already know (never explain):** AI, LLM, model, prompt, token, API, inference, fine-tuning, RAG, agent, open-weight model, GPU, latency, context window.
- **What they want:** what changed, why it matters, what to do next.
- **What they hate:** being talked down to, riddle-style headlines, unsourced claims, and vendor marketing dressed up as news.

**Tone:** direct, calm, specific. Short sentences. No hype. A smart colleague explaining what happened, not a marketer selling it.

## 4. Scope

| In scope | Out of scope |
| --- | --- |
| Five RSS feeds as sources | Search by meaning (pgvector) |
| One model that picks, writes, and checks | Multi-agent newsroom with ten roles |
| Schema check, style check, and link check | Social posts and analytics |
| Review page with approve step and practice mode | Google / GitHub sign-up |
| Mailing list tool with double opt-in | Off-server backup (tracked as a to-do) |
| Welcome email, unsubscribe, privacy page | Fully automatic sending |

## 5. Issue format

- **Length:** about four minutes of reading; 3 to 4 stories.
- **Each story:** headline, short body, "Why it matters", "What you can take from this", source link.
- **Machine-readable:** every issue is JSON that follows a fixed schema (see `CONTRACT.md`). `why` and `take` are required and have length limits.

**Subject line:** concrete, no riddles. Example: "OpenAI ships a cheaper model; Hugging Face adds agent tooling".
**Preheader:** one sentence that adds information, not a repeat of the subject.

## 6. Functional requirements

| ID | Requirement | Priority |
| --- | --- | --- |
| F1 | Collector reads the five configured RSS feeds on a schedule and stores items in the database. | Must |
| F2 | Pipeline picks 3 to 4 stories, researches each at its source, and writes a draft in the issue schema. | Must |
| F3 | Validator rejects drafts with missing fields or wrong lengths. | Must |
| F4 | Link check: every link must load, and only pages an agent opened may be cited. | Must |
| F5 | Style check: code flags banned words, first person, emoji, and explaining terms the reader already knows. | Should |
| F6 | Review page: edit, preview, send a test to the owner, and approve. | Must |
| F7 | Approval is the only path to sending. Drafts do not expire, and the owner can approve at any time. | Must |
| F8 | Practice mode sends only to the owner. | Must |
| F9 | Sign-up form with double opt-in (confirm email, one click), plus working unsubscribe. | Must |
| F10 | Welcome email and a public privacy page. | Must |
| F11 | Nightly database backup with two weeks of retention. | Should |
| F12 | Public website with a subscribe form and an archive of every sent issue, plus RSS and a sitemap. | Must |

## 7. Pipeline

Each step has one small, clear job. The first version uses a single model in all roles; roles can be split later.

| Step | What happens | Checked by |
| --- | --- | --- |
| 1 Collect | Read feeds, save items | Script, no model |
| 2 Pick | Choose 3 to 4 stories from the pool | Schema |
| 3 Research | Open each source and note the facts | Opened-pages log |
| 4 Write | Draft one section at a time, then the intro | Schema, length |
| 5 Review | Model critiques; writer fixes flagged notes | Style check |
| 6 Final checks | Links load, sources were opened | Code |
| 7 Human review | Owner edits and approves | Approve button |
| 8 Send | Approved issue goes to the confirmed list immediately | Approval record + send log |
| 9 Publish | Sent live issue appears in the public archive and RSS feed | Status + channel filter |

## 8. Technical requirements

- Run on one server with Docker Compose: database, mailing list tool (listmonk), app, web server.
- No public ports except the web server. Only reader pages (sign-up, confirm, unsubscribe) are public; the list tool's admin screen is never public. listmonk is reachable on `127.0.0.1:9000` only, for an SSH tunnel during setup.
- All secrets in `.env`, never in the repo. `.env.example` contains names only.
- Agents get a restricted database account and cannot reach the mailing tool.
- Email via an SMTP provider on the newsletter domain, with SPF, DKIM, and DMARC passing. Amazon SES or Resend is recommended for production; Gmail SMTP is for local testing.
- Website is served by the app: the home page, archive, issue pages, RSS feed, and sitemap are rendered from sent live issues in the database. Only the sign-up form writes data.
- One OpenAI-compatible chat model, configured by environment variables (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`) so the vendor can be changed without code changes.
- Time zone: Asia/Kolkata. The pipeline drafts at 05:30. The owner reviews and approves whenever they are ready; approval publishes the issue, and the owner clicks Send when they want it emailed. Drafts never expire.

## 9. Guardrails (never hand over)

- **Secrets:** the IDE uses variable names; Vaishnavi keeps the values.
- **Sending to real people:** Vaishnavi approves every send.
- **Identity:** Vaishnavi sets the sender name and address.
- **One-way switches:** Vaishnavi opens sign-up and deletes data.
- **The truth:** Vaishnavi makes the final call on what is correct.

## 10. Success metrics

| Metric | Target |
| --- | --- |
| Practice issues reviewed before launch | 3 or more |
| Broken links in a sent issue | 0 |
| Issues sent without approval | 0 |
| Email auth (SPF, DKIM, DMARC) | All pass |
| Confirmed subscribers at launch | At least 25 |
| Time for owner to review a draft | 15 minutes or less |

## 11. Timeline

| Day | Date | Goal | Done when |
| --- | --- | --- | --- |
| 1 | 4 Dec 2026 | Decisions (SPEC.md, reader, issue schema) | You can write one issue by hand |
| 2 | 5 Dec 2026 | Server and email | A test email lands in the inbox |
| 3 | 6 Dec 2026 | First pipeline | It produces a draft with sources |
| 4 | 7 Dec 2026 | Checks and review | Code stops a bad draft |
| 5–6 | 8–9 Dec 2026 | Practice | You have reviewed three issues |
| 7 | 10 Dec 2026 | Launch | Real people have confirmed |

## 12. Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Model cites links it never opened | Log opened pages; reject any link not in the log; add a test |
| Tone talks down to readers | Write the reader down; style check with pass and fail test sentences |
| Emails land in spam | Verify SPF, DKIM, DMARC from real test headers; exit SES sandbox |
| A bad draft is sent | Approval-only send path; practice mode on until launch |
| Pipeline fails on real runs | Find the cause first, change one thing at a time, keep a smoke test |
| Backup lives only on the server | Recorded as a known to-do; copy off-server after launch |
| Model invents a fact inside a cited page | Research step stores excerpts; writer may only use those excerpts; owner checks the surprising ones |

## 13. Launch checklist

- [ ] Reader is written down.
- [ ] Three practice issues reviewed.
- [ ] Every link in an issue opens.
- [ ] Code checks every draft.
- [ ] Nothing goes out without approval.
- [ ] SPF, DKIM, and DMARC pass.
- [ ] Out of the SES sandbox.
- [ ] Sign-up and unsubscribe work.
- [ ] Privacy page is up.
- [ ] No secrets in the repo.

## 14. Decisions (resolved open questions)

| Question | Decision |
| --- | --- |
| Which topic and reader? | AI for software developers; sentence above. |
| Which five RSS feeds? | OpenAI News, Google AI Blog, Hugging Face Blog, Simon Willison's Weblog, TechCrunch AI. |
| Which model and plan? | One OpenAI-compatible chat model, chosen at install; everything is configured by env vars. Start on a mid-tier paid plan with enough daily quota. |
| Send time and approval cut-off? | Pipeline drafts 05:30 IST. No cut-off, no discard time, no fixed send hour: approval publishes immediately and Send can be clicked at any time. |
| Domain and sender? | `aibrief.dev` (confirm availability and buy before Day 2); sender `Vaishnavi Thekkekkara <vaishnavi@aibrief.dev>`. |
| Launch subscriber target? | 25 confirmed subscribers. |

## 15. Open items for Day 2

- Buy the domain and create the SES identity.
- Create SPF, DKIM, and DMARC records; request SES production access.
- Create the listmonk list with **double opt-in** enabled and record its ID.
- Fill `.env` from `.env.example` and keep it off git.

## 16. v2 additions

v2 keeps every v1 guardrail and adds a public product surface. The send path is
unchanged: an issue still needs an approval row written by the owner.

### 16.1 Public website

- Modern light and dark theme with a persisted toggle. The theme is stored in
  `localStorage`; the first visit follows the operating system preference.
- Home page: headline, latest issue, subscribe card, topic chips, recent issues,
  and a short explanation of the production process.
- Archive: every sent live issue, newest first, with pagination and search.
- Issue page: 3–4 stories, each with body, **Why it matters**, **What to try**,
  and a source link. A story is never published before the live issue is sent.
- About and How it is made pages. Copy is factual and names the checks.
- Privacy page updated for the sign-in cookie and the machine-readable files.

### 16.2 Reader email login

- Passwordless sign-in by email code. No password is stored.
- A six-digit code and a signed token are emailed; entering the code sets a
  longer-lived signed cookie. Rotating `SESSION_SECRET` invalidates every code
  and signs everyone out.
- `/account` shows the signed-in address, subscription status, and an
  unsubscribe button. Unsubscribe calls the listmonk API.
- Sign-in and sign-up are rate-limited and use a honeypot. Responses do not
  reveal whether an address exists.

### 16.3 Sharing

- X and LinkedIn share intents.
- Copy-link button for Instagram and any other app.
- Native Web Share API button where the browser supports it.

### 16.4 Machine-readable publishing

- `GET /archive/YYYY-MM-DD.md` returns the issue as Markdown.
- `GET /archive/YYYY-MM-DD.json` returns the issue as JSON.
- `GET /feed.json` returns JSON Feed 1.1.
- `GET /llms.txt` describes the publication, every issue, the MCP tools, and
  the fact that agents cannot send email.
- `GET /rss.xml` and `GET /sitemap.xml` remain.
- `GET /api/search?q=` returns JSON search results; `/search` renders the same
  query as HTML.

### 16.5 MCP server

The MCP server is available over stdio (`python -m newsletter.mcp_server`) and
over Streamable HTTP at `/mcp`. If `MCP_TOKEN` is set, every HTTP request must
send `Authorization: Bearer <token>`.

Tools:

| Tool | What it does | Can it send? |
| --- | --- | --- |
| `list_issues` | List published issues. | No |
| `get_issue` | Read one published issue, stories, and sources. | No |
| `search_issues` | Search published issues. | No |
| `collect_feeds` | Fetch the configured RSS feeds. | No |
| `create_draft` | Collect, research, write, check, and save a draft. | No |
| `list_drafts` | List drafts waiting for review. | No |
| `get_issue_status` | Read status, approval, and send time. | No |
| `subscribe_email` | Add an address to the double opt-in list. | No |

There is deliberately no `send` or `approve` tool. The MCP response for a new
draft includes the owner review URL. The owner reads the draft and approves it;
approval publishes the issue and writes the approval row; Send emails it and
requires that row. A draft without an
approval row cannot pass the send path.

### 16.6 v2 non-goals

- Paid tiers, advertising, sponsored stories, comments, and multiple
  newsletters.
- Any send without owner approval.
- Off-server backups. This remains a tracked to-do; the local nightly backup is
  unchanged.
- Google, GitHub, or Apple OAuth. Email sign-in codes are the v1 login path.
