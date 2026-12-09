# SPEC — decisions and architecture

Owner: Vaishnavi Thekkekkara
Topic: AI for software developers
Launch: 10 December 2026

## Product decisions

| Decision | Value |
| --- | --- |
| Reader | A software developer who wants AI news without jargon or hype. |
| Cadence | One issue at a time, 3–4 stories, about four minutes. |
| Send time | Immediately when the owner approves. No fixed send hour. |
| Approval cut-off | None. Drafts do not expire. |
| Practice mode | On until launch. Sends only to the owner's inbox. |
| Sender | Vaishnavi Thekkekkara `<vaishnavi@aibrief.dev>` (domain to confirm). |
| Voice | Direct, calm, specific; no first person, no hype, no emoji. |
| Sources | Five RSS feeds, listed in `.env.example` as `FEEDS`. |

## Stack

| Layer | Choice | Why |
| --- | --- | --- |
| App + review UI | Python 3.12, FastAPI, Jinja2 | Small surface, easy to test, server-rendered review page. |
| Scheduler | APScheduler (in the app container) | One container, no external cron service. |
| Database | PostgreSQL 16 | Same database engine listmonk already needs. |
| Mailing list | listmonk | Double opt-in, unsubscribe, campaign sending. |
| Email | Any SMTP provider | SES or Resend with a verified domain for production; Gmail for local testing. |
| Edge | Caddy 2 | TLS, static files, path-based proxying. |
| Model | One OpenAI-compatible chat model | Vendor-neutral; configured by env vars. |

## Container map

```
internet
   |
 Caddy (80/443)  ── /, /archive/*, /articles, /latest, /rss.xml, /feed.json, /llms.txt,
   |                 /sitemap.xml, /robots.txt, /privacy, /about, /how,
   |                 /search, /login*, /account*, /logout, /static/*, /api/*,
   |                 /mcp*, /review*  ──> app:8000
   |  └── /subscription/*, /public/*, /link/*, /campaign/* ──> listmonk:9000
   |
   +── app ──> db (newsletter)
   +── app ──> listmonk admin API (server-side only)
   +── listmonk ──> db (listmonk)
   +── backup ──> db
```

- Only Caddy publishes host ports.
- listmonk is bound to `127.0.0.1:9000` on the host for SSH-tunnel setup; `/admin` and `/api` are never proxied by Caddy.
- The app serves the public website, archive, issue pages, RSS, sitemap, review UI, and sign-up API. The home page shows the latest sent issue instead of a static sample.
- The public archive queries `status IN ('approved', 'sending', 'sent')`. An issue publishes as soon as the owner approves it; drafts and discarded issues do not appear.
- A started campaign is `sending` until listmonk reports it finished; only then does it become `sent`.
- The app has two database URLs: `DATABASE_URL` (read/write app role) and `AGENT_DATABASE_URL` (restricted agent role). The collector and pipeline use the agent role.
- The agent role cannot read approvals, send logs, or listmonk's database. The app role owns subscriber-facing writes.
- Secrets live in `.env`; `.env.example` documents names only.

## Data flow

1. **Collect** (every 2 hours): fetch feeds with a browser-like user agent, upsert items by `(feed_url, guid)`.
2. **Pick** (05:30 daily): send recent candidates to the model, require JSON with 3–4 item IDs and a one-line angle.
3. **Research**: fetch each chosen source, strip it to text, save to `opened_pages` with URL, final URL, status, SHA-256.
4. **Write**: model receives only the metadata and research excerpts; returns contract JSON.
5. **Review**: model critiques against the reader rules; writer gets one rewrite attempt with the notes.
6. **Final checks**: schema, style, provenance, and live link check. Any failure aborts the draft; nothing reaches the review page.
7. **Human review**: owner edits, previews, sends a test email, approves, or discards.
8. **Approve**: writes the approval row, sets `status='approved'`, and publishes the issue. **Send**: sends only after approval. Practice mode emails the owner; live mode starts the listmonk campaign to confirmed subscribers.
9. **Publish**: once a live issue is sent, it appears on the public home page, archive, issue pages, RSS, and sitemap. Practice issues are never published.

## Security decisions

- No public listmonk admin. Setup via `ssh -L 9000:127.0.0.1:9000`.
- Review page uses HTTP Basic auth; POST routes also check the `Origin` header.
- Sign-up has a honeypot field and returns the same message whether or not an address exists.
- The agent database role has no access to subscribers, approvals, or send logs; subscriber data stays in listmonk.
- Sign-up calls listmonk with `preconfirm_subscriptions=false`, so double opt-in is enforced by listmonk.
- Emails are sent through listmonk in live mode (optionally via the app's authenticated messenger and its SMTP path); test emails and sign-in codes use the configured SMTP provider directly.
- Nightly `pg_dump` with 14-day retention. Off-server copy is a known to-do.

## What is deliberately not built

- pgvector search, extra agent roles, social distribution, analytics dashboard, OAuth sign-up, automatic sending.

## v2 public site and auth

| Concern | Decision |
| --- | --- |
| Rendering | Server-rendered Jinja2 pages from PostgreSQL. No static build step. |
| Theme | CSS variables for light/dark, `data-theme` on `<html>`, `localStorage`, OS preference on first visit. |
| Search | `ILIKE` over subject, preheader, intro, and `stories::text`. `%`, `_`, and `\` are escaped. |
| Machine files | `.md` and `.json` per issue, `/feed.json`, `/llms.txt`, `/rss.xml`, `/sitemap.xml`. |
| Reader login | Signed email code token (six digits) + signed session cookie. Stateless; no auth table. |
| Login limits | In-memory per-IP, per-email, and per-token limits. The app runs one Uvicorn worker, so this is sufficient. |
| Session cookie | `HttpOnly`, `SameSite=Lax`, `Secure` when the request is HTTPS. |
| Account page | Reads subscription status from listmonk; unsubscribe patches the subscriber to `disabled`. |
| Sharing | X and LinkedIn intents, copy-link, and native Web Share API. No third-party scripts. |

`SESSION_SECRET` signs both the login code token and the session cookie.
Rotating it invalidates every outstanding code and session. `LOGIN_CODE_TTL_MINUTES`
and `SESSION_TTL_DAYS` control the lifetimes.

## v2 MCP

| Concern | Decision |
| --- | --- |
| SDK | `mcp>=2.3,<3`, `MCPServer` from `mcp.server`. |
| Transports | stdio (`python -m newsletter.mcp_server`) and Streamable HTTP at `/mcp`. |
| Auth | `Authorization: Bearer $MCP_TOKEN` (or `X-MCP-Token`) when the token is set. |
| Tools | Read published issues, search, collect, create draft, list drafts, status, subscribe. |
| Sending | Not exposed. `create_draft` returns the review URL; approval remains in `/review`. |
| Lifespan | The FastAPI lifespan enters `mcp.session_manager.run()` because the MCP app is mounted. |

The MCP app is mounted at `/mcp` with `streamable_http_path="/"`. The transport
security allowlist includes the site host, `localhost`, and `127.0.0.1`, so the
same code works behind Caddy and on a laptop.

## v2 security notes

- MCP cannot send or approve. The approvals table remains the only gate on the
  send path.
- The MCP token is compared with `secrets.compare_digest`.
- Login and sign-up responses are deliberately vague about whether an address
  exists.
- `llms.txt`, `feed.json`, `.md`, and `.json` contain only published issue text
  and source links, never subscriber data.
- Caddy adds `X-Content-Type-Options`, `X-Frame-Options`, and
  `Referrer-Policy`. Only Caddy publishes host ports.
