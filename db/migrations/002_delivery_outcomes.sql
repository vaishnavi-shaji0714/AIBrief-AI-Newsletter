-- Adds truthful terminal delivery outcomes, separate from listmonk's own
-- campaign status. listmonk reports a campaign "finished" after draining its
-- queue even when every messenger request failed, so the app resolves finished
-- campaigns against `messenger_sends` and the expected recipient count.
--
-- Apply exactly once to an existing database (Neon and the local Docker volume)
-- before deploying the app:
--
--   psql "$DATABASE_URL" -f db/migrations/002_delivery_outcomes.sql
--
-- Run this file on its own: `ALTER TYPE ... ADD VALUE` cannot add a value and
-- then use it in the same transaction.

ALTER TYPE issue_status ADD VALUE IF NOT EXISTS 'partial';
ALTER TYPE issue_status ADD VALUE IF NOT EXISTS 'failed';
