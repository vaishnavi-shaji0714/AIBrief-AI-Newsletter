#!/usr/bin/env bash
set -euo pipefail

# Least-privilege roles.
# newsletter_agent: collect + research + write drafts. No approvals, send logs,
# signup data, or listmonk database access.
# newsletter_app:   review, approve, send, and sign-up bookkeeping.

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" <<'EOSQL'
GRANT CONNECT ON DATABASE newsletter TO newsletter_app, newsletter_agent;
GRANT USAGE ON SCHEMA public TO newsletter_app, newsletter_agent;

GRANT SELECT, INSERT, UPDATE ON items TO newsletter_agent;
GRANT SELECT, INSERT, UPDATE ON issues TO newsletter_agent;
GRANT SELECT, INSERT ON opened_pages TO newsletter_agent;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO newsletter_agent;

GRANT SELECT ON items TO newsletter_app;
GRANT SELECT, INSERT, UPDATE ON issues TO newsletter_app;
GRANT SELECT, INSERT ON opened_pages TO newsletter_app;
GRANT SELECT, INSERT ON approvals TO newsletter_app;
GRANT SELECT, INSERT ON send_log TO newsletter_app;
GRANT SELECT, INSERT, DELETE ON signup_events TO newsletter_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON messenger_sends TO newsletter_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO newsletter_app;
EOSQL
