# The AI Brief for Developers

An agent-written AI newsletter with a human on the send button. Built for
Vaishnavi Thekkekkara from the PRD in `PRD.md`.

**What it does**

- Collects five developer-relevant AI feeds.
- Uses one OpenAI-compatible model to pick 3–4 stories, write the draft, and critique it.
- Researches every story at its source and logs the opened page.
- Enforces schema, style, source provenance, and live links in code.
- Shows a review page where the owner edits, previews, sends a test, and approves.
- Publishes a public website with a subscribe form, a latest issue, and an archive of every sent issue.
- Serves a modern light/dark reading experience with search, About, and How it is made pages.
- Adds email sign-in with a six-digit code so readers can see their subscription status and unsubscribe.
- Adds share actions for X, LinkedIn, copy-link, and the native Web Share API.
- Generates RSS, JSON Feed, a sitemap, per-issue Markdown and JSON, and `/llms.txt`.
- Runs an MCP server for reading the archive, collecting feeds, and creating drafts for human review.
- Sends practice issues only to the owner. Live issues go through listmonk to confirmed subscribers when the owner clicks Send after approval.
- Uses listmonk double opt-in, one-click unsubscribe, and any SMTP provider (SES, Resend, Gmail for testing).
- Optional production path: listmonk calls this app's authenticated messenger, which sends through Gmail SMTP on Vercel, so a free Render instance never opens an SMTP connection.

Read `PRD.md` for the product decisions and `SPEC.md` for the architecture.

## Repository map

```
PRD.md / SPEC.md / CONTRACT.md   product, decisions, issue schema
docker-compose.yml               db, listmonk, app, Caddy, backup
docker-compose.local.yml         loopback-only preview without Caddy/TLS
Caddyfile                        public edge and route allow-list
.env.example                     names only; copy to .env and fill
db/init/                         schema + least-privilege roles
app/                             public site, archive, pipeline, checks, review UI, tests
```

## Prerequisites

- Docker Desktop or Docker Engine with Compose v2.
- A server with ports 80 and 443 reachable (for Caddy TLS) when you go live.
- An OpenAI-compatible model endpoint, API key, and model name.
- A domain and an SMTP provider. Amazon SES or Resend with a verified domain is recommended for real subscribers; Gmail SMTP is fine for local testing.
- Two passwords you generate: database passwords and the review password.

## 1. Configure

```powershell
Copy-Item .env.example .env
```

Fill every empty value in `.env`. Do not commit it. Notes:

- `NEWSLETTER_DOMAIN` must be a bare domain such as `aibrief.dev`, not a URL.
- `SITE_URL` must match the public origin exactly, e.g. `https://aibrief.dev`.
- `LLM_MODEL` is the model identifier your provider expects. Use a chat model
  that accepts `temperature` and JSON mode; reasoning-only models may reject
  those parameters.
- `REVIEW_PASSWORD` protects `/review` with HTTP Basic auth.
- `SESSION_SECRET` signs reader sign-in codes and session cookies. Generate it
  with `python -c "import secrets; print(secrets.token_hex(32))"`. Rotating it
  invalidates every outstanding code and signs every reader out.
- `MCP_TOKEN` protects the private `/mcp/` endpoint. Generate it the same way.
  An empty token makes HTTPS deployments fail closed with HTTP 503; only local
  HTTP development can use the private endpoint without a token.
- `PRACTICE_MODE=true` until three practice issues are reviewed.

The Compose file builds `DATABASE_URL` and `AGENT_DATABASE_URL` from the
database passwords, so the app and agent use different database roles.

### Using Groq

Groq works because it exposes an OpenAI-compatible API. An API key never
carries a model with it; you still choose a model per request. Create a key at
<https://console.groq.com/keys>, then set:

```dotenv
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=gsk_...
LLM_MODEL=openai/gpt-oss-120b
```

To see the model IDs your key can use:

```powershell
docker compose exec app python -m newsletter.cli models
```

Model IDs change; trust that command over this page. At the time of writing,
`openai/gpt-oss-120b` is the strongest production model on Groq's free plan.

**The free plan has a low token limit.** Groq's free tier is roughly 30
requests/minute, 1,000 requests/day, **8,000 tokens/minute**, and 200,000
tokens/day per model. The default pipeline sends more than 8k tokens in a
single picker call (120 candidates with 400-character summaries), so it will
be rejected with `429 Too Many Requests`.

The local `.env` already uses compact values that fit:

```dotenv
LLM_PICK_LIMIT=50
LLM_CANDIDATE_SUMMARY_CHARS=180
RESEARCH_EXCERPT_CHARS=2200
LLM_MAX_TOKENS=3072
```

Those knobs also exist in `.env.example`. Lower them further if Groq still
returns 429 or 413. The client retries 429/5xx responses using `Retry-After`,
so a draft may pause for a minute before continuing. A 413 means the prompt
plus `LLM_MAX_TOKENS` is over the per-minute limit; lower one of them.

Compact payloads trade some story choice and research depth for fitting the
free tier. If quality drops, the options are Groq's paid developer plan (much
higher limits, still inexpensive at one issue a day) or a free provider with a
larger TPM allowance.

## 2. Start

```powershell
docker compose up -d --build
docker compose ps
docker compose logs -f app
```

What starts:

| Service | Role | Public? |
| --- | --- | --- |
| `web` (Caddy) | TLS, static site, proxying | Yes, 80/443 |
| `app` | Public site, archive, pipeline, review UI, sign-up API, scheduler | No |
| `db` | PostgreSQL for the newsletter and listmonk | No |
| `listmonk` | Mailing list and campaign sender | Loopback only |
| `backup` | Nightly `pg_dump` of the newsletter DB, 14-day retention | No |
| `backup-listmonk` | Nightly `pg_dump` of the listmonk DB (subscribers), 14-day retention | No |

### Local preview (no domain or TLS)

On a laptop you usually do not want Caddy to request a certificate for the real
domain. Use the local override and start only these services:

```powershell
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d db listmonk app
```

Then open:

- Website: `http://localhost:8000/`
- Archive: `http://localhost:8000/archive`
- Review page: `http://localhost:8000/review`
- listmonk admin: `http://localhost:9000`

The app and listmonk are published on loopback only. The full stack from
`docker compose up -d` is for the server, where `NEWSLETTER_DOMAIN` points at
the machine and Caddy can obtain TLS.

### Public site

The app serves the whole reader-facing site. No separate static build is needed.

| Route | What it shows |
| --- | --- |
| `/` | Hero, latest issue, subscribe card, topic chips, recent issues |
| `/archive` | Every sent issue, paginated |
| `/articles` | Short alias that redirects to `/archive` |
| `/archive/YYYY-MM-DD` | One issue with its stories, sources, share actions, and subscribe form |
| `/archive/YYYY-MM-DD.md` | The same issue as Markdown |
| `/archive/YYYY-MM-DD.json` | The same issue as JSON |
| `/latest` | Redirects to the newest issue |
| `/search?q=` | Search published issues |
| `/api/search?q=` | Search results as JSON |
| `/about` | What the newsletter is and who it is for |
| `/how` | The exact production and approval steps |
| `/login` | Reader email sign-in: enter an address, then a six-digit code |
| `/account` | Signed-in reader subscription status and unsubscribe |
| `/rss.xml` | RSS 2.0 feed of recent issues |
| `/feed.json` | JSON Feed 1.1 |
| `/llms.txt` | Publication summary, issues, MCP tools, and machine-readable links |
| `/sitemap.xml` | Home, archive, About, How, search, privacy, and every issue |
| `/privacy` | Privacy policy |
| `/mcp/` | Private MCP Streamable HTTP endpoint (Bearer token required in production) |
| `/mcp/public/` | Public, read-only MCP Streamable HTTP endpoint |
| `/review` | Owner-only review queue |

The archive reads only issues with `status = 'sent'` and `channel = 'live'`.
Practice issues and drafts never become public. Until the first live issue is
sent, the home page and archive show a friendly "first issue" state.

### Reader sign-in

`/login` sends a six-digit code to the address entered. The code is valid for
`LOGIN_CODE_TTL_MINUTES` (10 by default). Entering it opens `/account`, which
shows the listmonk subscription status and an unsubscribe button. No password
or reader account is stored. Codes are accepted only for addresses that are
already on the list, and unknown addresses receive the same generic response.

### MCP servers

The public, read-only Streamable HTTP endpoint is
`https://aibrief-ai-newsletter.vercel.app/mcp/public/`. It is stateless and
requires no authentication. It exposes exactly three tools and only published
`live` issues:

- `list_issues`
- `get_issue`
- `search_issues`

Example configuration for clients using the common `mcpServers` HTTP format:

```json
{
  "mcpServers": {
    "aibrief-public": {
      "type": "http",
      "url": "https://aibrief-ai-newsletter.vercel.app/mcp/public/"
    }
  }
}
```

For MCP Inspector, choose **Streamable HTTP**, enter that URL, and leave
authentication empty. The endpoint returns empty `resources/list` and
`prompts/list` results. A request to `/mcp/public` without the final slash gets
a 307 redirect to `/mcp/public/`.

The existing `/mcp/` endpoint remains private, requires the `MCP_TOKEN` Bearer
header on HTTPS deployments, and retains all eight tools. It is also stateless
for serverless compatibility. No OAuth discovery endpoint is implemented:
OAuth is not needed for the public endpoint, and the private endpoint uses its
existing Bearer-token authentication. A client that supports only OAuth must
use a different client or the public endpoint.

The private server can also be run over stdio:

```powershell
# stdio transport
docker compose exec -T app python -m newsletter.mcp_server
```

For private remote access, configure your MCP client to use
`https://<NEWSLETTER_DOMAIN>/mcp/` and send:

```text
Authorization: Bearer <MCP_TOKEN>
```

Keep the token in the client's secret store; do not put it in a shared config.

Private tools:

| Tool | What it does |
| --- | --- |
| `list_issues` | List published live issues. |
| `get_issue` | Read a published live issue by date. |
| `search_issues` | Search published live issues. |
| `collect_feeds` | Fetch the configured RSS feeds. |
| `create_draft` | Generate a draft for human review. |
| `list_drafts` | List drafts waiting for review. |
| `get_issue_status` | Read issue status and approval details. |
| `subscribe_email` | Start the existing double opt-in subscription flow. |

`create_draft` returns a `review_url`. The owner must open that URL, review, and
approve the draft. There is no MCP tool that approves or sends an issue. The
public endpoint has a 16 KiB request-body cap, 5-second database statement
timeout, 10-second request timeout, and a best-effort 120-request/minute
per-warm-instance limit. These process-local limits do not provide a global
distributed rate limit across serverless instances.

## 3. Finish listmonk setup

listmonk is intentionally not public. Reach its admin UI through an SSH tunnel
on the server (or directly on a local machine):

```powershell
ssh -L 9000:127.0.0.1:9000 user@your-server
```

Open `http://localhost:9000` and:

1. Log in with `LISTMONK_ADMIN_USER` / `LISTMONK_ADMIN_PASSWORD` from `.env`.
2. **Create the newsletter list** with **double opt-in** enabled. Record its numeric ID.
3. **Create an API user** (Admin → Users) with permission to manage subscribers and campaigns. Copy its token.
4. Put the list ID and token in `.env`:
   - `LISTMONK_LIST_ID=1`
   - `LISTMONK_API_TOKEN=...`
   - `LISTMONK_API_USER=...`
5. In **Settings → SMTP**, configure the same SMTP provider the app uses:
   host, port 587, username/password, and the sender address. Send a test email
   from listmonk. This is the path that sends double opt-in confirmations and
   live campaigns.
6. In **Settings → Appearance**, upload a logo and set the public pages to match
   the site if you want a custom confirmation page.
7. Edit the subscription opt-in email so it reads as a short welcome: what the
   newsletter is, how often it arrives, and that the confirm link expires. This
   is the reader's first email, so it is the welcome email for v1.
8. Restart the app so it picks up the new token:

```powershell
docker compose up -d app
```

The listmonk installation prints a generated API token in the first-run logs if
you set `LISTMONK_ADMIN_API_USER`:

```powershell
docker compose logs listmonk | Select-String LISTMONK_ADMIN_API_TOKEN
```

You can also create a fresh API user in the UI at any time.

### 3b. Deliver live campaigns from the app (no SMTP from Render)

Render's free web services block outbound SMTP ports. Keep listmonk on Render
for lists, templates, archives, and campaign state, but let the Vercel app do
the actual SMTP send through the existing Gmail/Workspace credentials.

1. Apply the database migrations once to Neon (and to the local Docker volume):

   ```powershell
   psql "$env:DATABASE_URL" -f db/migrations/001_messenger_and_delivery_status.sql
   # Run 002 on its own: ALTER TYPE ... ADD VALUE cannot add and use a value
   # in the same transaction.
   psql "$env:DATABASE_URL" -f db/migrations/002_delivery_outcomes.sql
   # Run 003 separately before deploying the skipped-outcome handling.
   psql "$env:DATABASE_URL" -f db/migrations/003_skipped_delivery_outcomes.sql
   ```

   The migration also grants the least-privilege `newsletter_app` role access
   to the new table when that role exists. On Neon the app usually connects as
   the table owner, so no extra grant is needed.

2. In listmonk, open **Settings → Messengers** and add a messenger:

   - **Name:** `aibrief-email`
   - **URL:** `https://<your-vercel-app>/api/messenger`
   - **Username / Password:** the values of `MESSENGER_USERNAME` and
     `MESSENGER_PASSWORD`

   The messenger must be enabled. listmonk posts one recipient per request and
   expects `200 OK`; anything else is treated as a send error and retried.

3. Set these Vercel environment variables:

   ```text
   LISTMONK_MESSENGER=aibrief-email
   MESSENGER_USERNAME=<long random name>
   MESSENGER_PASSWORD=<long random password>
   MESSENGER_DAILY_LIMIT=400
   PRACTICE_MODE=true
   ENABLE_SCHEDULER=false
   ```

   Keep `LISTMONK_MESSENGER=email` only for local development. Existing draft
   campaigns are updated in place the first time they are sent; a campaign that
   has already started with a different messenger is never rewritten.

4. The listmonk API user needs subscriber read/manage permissions and manage
   access to the `LISTMONK_LIST_ID` list, plus the campaign permissions already
   used by the app. It does **not** need `subscribers:sql_query`; subscriber
   lookups use listmonk's documented `search` parameter and match the address
   exactly in the app. The messenger endpoint fails closed if it cannot verify
   a recipient.

What the endpoint enforces:

- HTTP Basic auth with constant-time comparisons. Missing credentials return
  `503`; wrong credentials return `401`. There is no anonymous relay.
- `subject`, `body`, `content_type`, `campaign`, and `recipients` are
  validated. listmonk v6.2.0 sends the stored content type unchanged; every type
  except `plain` is delivered as HTML, because listmonk renders `richtext`,
  `markdown`, and `visual` before the postback. Unsupported types and real
  attachments are rejected. The nullable shapes listmonk emits (`attachments:
  null`, untagged `tags`, empty `attribs`) are accepted.
- The sender is always `FROM_NAME` / `FROM_EMAIL`. A payload that tries to
  override the sender is rejected.
- Each recipient must be `enabled` and confirmed on `LISTMONK_LIST_ID`,
  checked against the listmonk API on every request. Consent/eligibility
  exclusions are recorded as `skipped`, never as delivered or as SMTP errors.
  listmonk v6.2.0 campaign selection excludes blocklisted and list-unsubscribed
  subscribers, but does not exclude globally disabled subscribers. Therefore
  the endpoint accepts Listmonk's valid `disabled`/`blocklisted` payload status
  and records those recipients as skipped without attempting SMTP.
- The website unsubscribe updates the newsletter list membership to
  `unsubscribed` through listmonk's native subscriber-list API. This preserves
  the subscriber and campaign history and excludes them from future campaigns.
  The website's subscribe form can resubscribe an unsubscribed/disabled reader
  only by resetting the double-opt-in list membership to `unconfirmed`; it
  enables a previously disabled record only after that explicit request.
  Blocklisted subscribers are never automatically restored. A fresh confirmation
  is required before delivery resumes.
- One SMTP message per recipient. The rendered body is sent unchanged, so
  listmonk's per-subscriber unsubscribe link survives. If listmonk ever forwards
  the body before rendering, a remaining `{{ UnsubscribeURL }}` placeholder is
  rejected instead of mailing a broken unsubscribe link.
- A persistent `messenger_sends` row keyed by campaign UUID + subscriber UUID
  makes retries idempotent. A completed pair returns `200` without sending
  again. A fresh in-progress pair returns `409`; a stale claim older than 15
  minutes can be retried.
- `MESSENGER_DAILY_LIMIT` is a rolling 24-hour cap across the whole app. Keep it
  below the Gmail/Workspace sending quota. The endpoint also caps a request at
  50 recipients and a body at 1 MB.
- Passwords, Authorization headers, and full subscriber addresses are never
  logged. Error text is redacted before it is logged or stored.

Starting a campaign is not the same as delivering it. The review page shows
`sending` between `approved` and `sent`. listmonk reports a campaign `finished`
after draining its queue even when every messenger request failed, so `finished`
alone is never treated as proof of delivery. The `/review` refresh button and
`python -m newsletter.cli sync` reconcile each finished campaign against the
`messenger_sends` ledger and listmonk's expected recipient count:

- all expected recipients delivered → `sent`
- some delivered, with failures/skips/missing recipients → `partial`, with
  delivery-error and consent-skip counts distinguished
- all expected recipients intentionally skipped → `skipped` (no SMTP attempt)
- none delivered and at least one delivery error or missing request → `failed`
- a pending/stale claim, a missing campaign UUID, or a missing expected count →
  remains `sending` with an explicit error so a false success is impossible

A cancelled campaign stays visible with an error and is never automatically
restarted.

Exactly-once delivery is not possible with SMTP. If Gmail accepts a message and
the app then crashes before writing the dedupe row, a later retry can duplicate
that one message. The 15-minute claim lease keeps the window small. Test with
`PRACTICE_MODE=true` and a small list before turning on live sending.

### Double opt-in on Render

listmonk v6.2.0's automatic opt-in email (`app.send_optin_confirmation`) uses
the built-in `email` messenger and listmonk's own SMTP settings. It does **not**
use the campaign messenger, so it cannot be delivered by the Vercel messenger.
v6.2.0 does support `type: "optin"` campaigns, which are sent through the
campaign's messenger, but those target every unconfirmed subscriber on a list;
they are a bulk re-opt-in tool, not a per-signup confirmation.

The safe production flow keeps double opt-in intact:

1. Set `app.send_optin_confirmation=false` on the Render listmonk service, so it
   stops trying to open SMTP.
2. Set `SEND_OPTIN_VIA_APP=true` on Vercel and `LISTMONK_PUBLIC_URL` to the
   public Render URL.
3. On sign-up, the app sends listmonk's own
   `/subscription/optin/<subscriber-uuid>?l=<list-uuid>` link through Gmail.
4. The subscription stays `unconfirmed` until the reader clicks that listmonk
   page. Nothing is pre-confirmed with `preconfirm_subscriptions`.

`SEND_OPTIN_VIA_APP` defaults to `false`, so nothing changes until both sides
are configured. Never set `preconfirm_subscriptions=true` as a shortcut; that
would bypass double opt-in.

## 4. Generate and review a draft

```powershell
docker compose exec app python -m newsletter.cli draft
```

Then open `https://<NEWSLETTER_DOMAIN>/review` and log in with
`REVIEW_USERNAME` / `REVIEW_PASSWORD`. From there you can:

- edit and save the draft,
- view the email preview,
- send a test to `OWNER_EMAIL`,
- approve (publishes the issue on the site), then send (practice mode emails the owner; live mode emails subscribers),
- discard.

Drafts do not expire. There is no approval cut-off and no send window: approve
whenever you are ready. Nothing is sent without an approval row in the
database. If a send fails, the issue stays approved and the review page shows
the error; **Send now** retries it.

Useful commands:

```powershell
docker compose exec app python -m newsletter.cli collect
docker compose exec app python -m newsletter.cli send
```

## 5. Daily draft automation

The [daily-newsletter workflow](.github/workflows/daily-newsletter.yml) runs
every day, including weekends, at **06:00 Europe/Berlin**. GitHub's
timezone-aware schedule follows CET/CEST daylight-saving changes. The workflow
uses a GitHub-hosted Ubuntu runner and the same Python 3.12 application
dependencies. A separate date step uses the application's `ZoneInfo` setting
and passes the resulting Berlin calendar date explicitly to the CLI.

The workflow runs only `python -m newsletter.cli draft --date ...`. That
command collects configured feeds, researches selected source pages, generates
and validates an issue, and stores it in Neon for the existing `/review`
dashboard. Draft status is not approval or publication: a human still reviews,
approves, and starts every send. `PRACTICE_MODE=false` selects the `live`
channel for the draft, but does not enable sending. The workflow does not start
APScheduler, call Listmonk, or receive any SMTP, Listmonk, messenger, session,
or review credentials.

### GitHub Actions configuration

Add these repository **Actions secrets** before enabling/running the workflow:

| Secret | Value |
| --- | --- |
| `DATABASE_URL` | Existing pooled Neon connection for the restricted `newsletter_app` role |
| `AGENT_DATABASE_URL` | Existing direct Neon connection for the restricted `newsletter_agent` role |
| `LLM_API_KEY` | Groq API key used by the production model |

No Actions variables are required. The workflow explicitly sets the supplied
production site URL, Groq base URL and `openai/gpt-oss-120b` model, plus
`TZ=Europe/Berlin`, `NEWSLETTER_TZ=Europe/Berlin`, `PRACTICE_MODE=false`, and
`ENABLE_SCHEDULER=false`. The documented feeds, 180-second timeout, three
retries, 3072-token limit, and Groq candidate/research limits (50 candidates,
180-character summaries, 2200-character excerpts) are also set explicitly.
If the working Vercel deployment uses different feed or model tuning values,
reconcile those non-secret values in the workflow before enabling it. The
workflow never reads or uploads `.env`.

To run it manually, open **GitHub → Actions → Daily newsletter draft →
Run workflow**, choose the trusted `main` branch, then inspect the run logs and
summary. Scheduled and manual runs share a non-cancelling concurrency group.
The checkout credential is not persisted, and the workflow token has only
`contents: read`. There are no push or pull-request triggers; the job also
refuses to run from a branch other than `main`.

### Duplicate and retry behavior

Before collecting feeds, the CLI checks for any non-discarded issue on the
requested calendar date. Existing drafts, approvals, and sent issues are left
untouched and produce a clearly logged successful no-op. At save time, a
PostgreSQL transaction-scoped advisory lock serializes generation for that
date across both channels; the existing partial unique index remains a second
guard for active issues within each channel. This needs no migration.

A failure before persistence leaves no issue and can be retried. If a run
finishes the database transaction but loses its runner before reporting
success, the retry detects and preserves the saved issue. A manually discarded
issue does not block a replacement, consistent with the existing database
index.

### Troubleshooting, cost, and disabling

- The job summary includes the Berlin date and draft-step outcome. A failed
  collection/database/LLM/research/persistence stage exits non-zero; inspect
  the sanitized stage and error type in the step log. The CLI redacts database
  URLs, API keys, auth values, HTTP URLs, and email addresses from its failure
  detail. GitHub provides its normal failed-workflow notification.
- An “existing issue” no-op is expected when a draft or any other active issue
  already exists for that date. Review that issue in `/review`; the automation
  will not replace it.
- If initialization fails, verify all three secrets are configured and use the
  existing `newsletter_app` pooled and `newsletter_agent` direct Neon
  connections. The workflow applies no migrations.
- To disable future runs, disable **Daily newsletter draft** in the repository
  Actions settings or remove its workflow file. No production service setting
  needs to change. To re-enable, restore the workflow on `main`.
- One daily run with the 30-minute job cap uses at most 900 runner-minutes in a
  30-day month (930 in a 31-day month); actual duration is expected to be much
  lower and should be measured from Actions usage. This repository is currently
  public, so standard GitHub-hosted Ubuntu runner usage is free. Recheck the
  repository's **Actions → Usage** page if visibility or GitHub's plan changes.
  The workflow adds no paid monitoring or hosting service.

The in-app APScheduler is a separate optional feature. It remains disabled for
the production deployment (`ENABLE_SCHEDULER=false`); do not enable it alongside
the GitHub workflow. Local deployments can still use the scheduler settings
`PIPELINE_HOUR`, `PIPELINE_MINUTE`, and `TZ`.

### Do not use Playwright to send email

Playwright is a browser automation tool. It is useful for testing that the
sign-up form, review page, and share buttons work. It is not an email sender
and should not be used to drive listmonk's admin UI: browser automation is
slow, breaks when the UI changes, and can double-send if a click is retried.
The supported send path is approval in `/review`, which calls listmonk's API.
`python -m newsletter.cli send` retries a failed send without touching the UI.

## 6. Domain, email auth, and launch

1. Point the domain's `A`/`AAAA` record at the server. Caddy obtains TLS automatically.
2. Verify the sending domain with your SMTP provider (Amazon SES or Resend) and add its DKIM records.
3. Add SPF and a DMARC record. Example for SES:
   - SPF: `v=spf1 include:amazonses.com ~all`
   - DMARC: `v=DMARC1; p=none; rua=mailto:dmarc@aibrief.dev`
   Start with `p=none`, inspect reports, then tighten.
4. If you use SES, request production access and leave the sandbox.
5. Send a test through listmonk and inspect the real headers for SPF, DKIM, and DMARC pass.
6. Review three practice issues. Check every link by hand.
7. Set `PRACTICE_MODE=false`, restart, and send the first live issue to confirmed subscribers.

The launch checklist in `PRD.md` is the source of truth.

## 7. Tests

The checks are pure Python and do not need Docker:

```powershell
Set-Location app
python -m pip install -r requirements-dev.txt
python -m pytest
```

Tests cover schema limits, duplicate detection, banned words, first person,
emoji, known-term explanations, tone, URL normalisation, auth token signing and
expiry, Markdown/JSON issue output, search escaping, email validation, public
route rendering, the MCP bearer gate, the reader sign-in flow, the custom
messenger (auth, payload validation, sender pinning, recipient eligibility,
duplicate requests, SMTP failures, partial failures), campaign messenger
selection, delivery-status reconciliation, and the app-sent double opt-in
confirmation. Draft automation tests also cover draft-only execution, duplicate
preservation, timezone/DST handling, retry safety, workflow policy, and
sanitized failure logging.

## Security notes

- `.env` is gitignored; `.env.example` has names only.
- listmonk's `/admin` and `/api` are never proxied by Caddy. Only reader routes
  (`/subscription`, `/public`, `/link`, `/campaign`) are public.
- The review page uses HTTP Basic auth over TLS. POST forms also check `Origin`.
- Reader sign-in uses a signed six-digit code token and an `HttpOnly`,
  `SameSite=Lax` session cookie. No password is stored. Rotating
  `SESSION_SECRET` invalidates every outstanding code and signs every reader
  out. Codes are only sent to addresses already on the list.
- `/mcp/` requires `Authorization: Bearer $MCP_TOKEN` in production and fails
  closed with HTTP 503 if `MCP_TOKEN` is empty. `/mcp/public/` has a separate
  registry containing only read-only published-content tools.
- `POST /api/messenger` requires `MESSENGER_USERNAME` / `MESSENGER_PASSWORD`.
  It rejects sender overrides, verifies every recipient against listmonk, and
  keeps a campaign+subscriber delivery ledger. Do not expose it without those
  credentials.
- The pipeline connects as `newsletter_agent`, which cannot read approvals, send
  logs, sign-up events, or listmonk's database. The review/send app connects as
  `newsletter_app`.
- Sign-up uses a honeypot, rate limit, and a generic response to avoid account
  enumeration. Double opt-in is enforced by listmonk.
- Backups are local to the server. Copying them off-server is a known to-do
  before launch; see `PRD.md` risks.

## Troubleshooting

- **App exits on start**: check `DATABASE_URL` construction and that `db` is healthy.
- **`/review` returns 503**: `REVIEW_PASSWORD` is empty.
- **Sign-up returns 503**: `LISTMONK_LIST_ID` or `LISTMONK_API_TOKEN` is missing.
- **Listmonk returns 403 for subscriber lookups**: the API user is using the
  raw SQL `query` parameter or lacks list read access. The app now uses the
  documented `search` parameter, so grant `subscribers:get` and list `get` on
  `LISTMONK_LIST_ID`; do not grant `subscribers:sql_query`.
- **Sign-in returns 503**: `SESSION_SECRET` or `SMTP_HOST` is missing.
- **Private MCP returns 401**: send `Authorization: Bearer <MCP_TOKEN>`.
- **Private MCP returns 503**: configure `MCP_TOKEN`; HTTPS deployments never
  make `/mcp/` unauthenticated when the token is absent.
- **MCP returns 421 behind a domain**: the site host is missing from the
  transport security allowlist. It is derived from `SITE_URL`; check that value.
- **Draft fails with "research failed"**: a source page needs JavaScript or
  blocked the bot. Remove that feed or replace the story source; do not weaken
  the opened-page rule.
- **Draft fails schema repeatedly**: lower the temperature, use a stronger model,
  or tighten the prompt. The validator is deliberately strict.
- **No emails**: configure listmonk SMTP, verify SES, and check the spam folder
  while the domain is new.
- **Messenger returns 401**: `MESSENGER_USERNAME` / `MESSENGER_PASSWORD` do not
  match the messenger entry in listmonk's Settings → Messengers.
- **Messenger returns 503**: the app cannot reach the listmonk API to verify a
  recipient, or `MESSENGER_USERNAME` / `MESSENGER_PASSWORD` are empty.
- **Review page says "sending" forever**: listmonk has not marked the campaign
  finished. Open the campaign in listmonk, then click **Refresh delivery
  status** or run `python -m newsletter.cli sync`.
- **Nothing sends after deploying the messenger**: run the migration and set
  `LISTMONK_MESSENGER=aibrief-email`; existing campaigns created with `email`
  are only repaired while they are still drafts.
