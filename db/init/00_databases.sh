#!/usr/bin/env bash
set -euo pipefail

: "${APP_DB_PASSWORD:?APP_DB_PASSWORD is required}"
: "${AGENT_DB_PASSWORD:?AGENT_DB_PASSWORD is required}"
: "${LISTMONK_DB_PASSWORD:?LISTMONK_DB_PASSWORD is required}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  -v app_pw="$APP_DB_PASSWORD" \
  -v agent_pw="$AGENT_DB_PASSWORD" \
  -v listmonk_pw="$LISTMONK_DB_PASSWORD" <<'EOSQL'
CREATE ROLE listmonk LOGIN PASSWORD :'listmonk_pw';
CREATE DATABASE listmonk OWNER listmonk;
CREATE ROLE newsletter_app LOGIN PASSWORD :'app_pw';
CREATE ROLE newsletter_agent LOGIN PASSWORD :'agent_pw';
EOSQL
