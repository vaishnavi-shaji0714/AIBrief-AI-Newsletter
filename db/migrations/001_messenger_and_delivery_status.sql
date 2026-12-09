-- Apply this once to an existing database (Neon and the local Docker volume).
-- psql "$DATABASE_URL" -f db/migrations/001_messenger_and_delivery_status.sql
--
-- `ALTER TYPE ... ADD VALUE` cannot be used in the same transaction that then
-- uses the new value, so run this file on its own before deploying the app.

ALTER TYPE issue_status ADD VALUE IF NOT EXISTS 'sending';

CREATE TABLE IF NOT EXISTS messenger_sends (
    id              bigserial PRIMARY KEY,
    campaign_uuid   uuid        NOT NULL,
    subscriber_uuid uuid        NOT NULL,
    email_hash      text        NOT NULL,
    status          text        NOT NULL DEFAULT 'sending'
        CHECK (status IN ('sending', 'sent', 'failed')),
    attempts        integer     NOT NULL DEFAULT 1,
    message_id      text,
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (campaign_uuid, subscriber_uuid)
);

CREATE INDEX IF NOT EXISTS messenger_sends_recent_idx
    ON messenger_sends (status, updated_at DESC);

-- The app connects as the least-privilege newsletter_app role in Docker. On a
-- single-role managed database (Neon) that role may not exist, so the grants
-- are skipped instead of failing the migration.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'newsletter_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON messenger_sends
            TO newsletter_app;
        GRANT SELECT ON signup_events TO newsletter_app;
        GRANT USAGE, SELECT ON SEQUENCE messenger_sends_id_seq
            TO newsletter_app;
    END IF;
END
$$;
