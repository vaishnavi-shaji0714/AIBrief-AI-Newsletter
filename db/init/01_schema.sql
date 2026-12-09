-- Newsletter application schema. Executed once by the Postgres container.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE items (
    id            bigserial PRIMARY KEY,
    feed_url      text        NOT NULL,
    guid          text        NOT NULL,
    title         text        NOT NULL,
    url           text        NOT NULL,
    summary       text,
    published_at  timestamptz,
    fetched_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (feed_url, guid)
);

CREATE INDEX items_published_idx ON items (published_at DESC NULLS LAST);
CREATE INDEX items_fetched_idx ON items (fetched_at DESC);

CREATE TYPE issue_status AS ENUM ('draft', 'approved', 'sending', 'sent', 'partial', 'failed', 'skipped', 'discarded');
CREATE TYPE issue_channel AS ENUM ('practice', 'live');

CREATE TABLE issues (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    issue_date           date         NOT NULL,
    channel              issue_channel NOT NULL DEFAULT 'practice',
    status               issue_status NOT NULL DEFAULT 'draft',
    subject              text         NOT NULL,
    preheader            text         NOT NULL,
    intro                text         NOT NULL,
    stories              jsonb        NOT NULL,
    model                text         NOT NULL,
    generated_at         timestamptz  NOT NULL,
    created_at           timestamptz  NOT NULL DEFAULT now(),
    approved_at          timestamptz,
    sent_at              timestamptz,
    discard_at           timestamptz  NOT NULL,
    listmonk_campaign_id integer,
    send_error           text
);

CREATE UNIQUE INDEX issues_one_active_per_day
    ON issues (issue_date, channel)
    WHERE status <> 'discarded';

CREATE INDEX issues_status_idx ON issues (status, discard_at);

CREATE TABLE opened_pages (
    id             bigserial PRIMARY KEY,
    issue_id       uuid        NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    url            text        NOT NULL,
    final_url      text        NOT NULL,
    status_code    integer     NOT NULL,
    content_sha256 text        NOT NULL,
    excerpt        text        NOT NULL,
    opened_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (issue_id, url)
);

CREATE INDEX opened_pages_issue_idx ON opened_pages (issue_id);

CREATE TABLE approvals (
    id          bigserial PRIMARY KEY,
    issue_id    uuid        NOT NULL UNIQUE REFERENCES issues(id) ON DELETE CASCADE,
    approved_by text        NOT NULL,
    approved_at timestamptz NOT NULL DEFAULT now(),
    note        text
);

CREATE TABLE send_log (
    id           bigserial PRIMARY KEY,
    issue_id     uuid        NOT NULL REFERENCES issues(id),
    kind         text        NOT NULL CHECK (kind IN ('test', 'practice', 'live')),
    recipient    text        NOT NULL,
    provider     text        NOT NULL,
    provider_ref text,
    sent_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX send_log_issue_idx ON send_log (issue_id);

CREATE TABLE signup_events (
    id         bigserial PRIMARY KEY,
    email_hash text        NOT NULL,
    action     text        NOT NULL CHECK (action IN ('signup', 'confirm', 'unsubscribe')),
    outcome    text        NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    ip_hash    text
);

-- Idempotency ledger for the custom listmonk messenger. One row per campaign
-- and subscriber, keyed by listmonk's UUIDs. Email addresses are hashed.
CREATE TABLE messenger_sends (
    id              bigserial PRIMARY KEY,
    campaign_uuid   uuid        NOT NULL,
    subscriber_uuid uuid        NOT NULL,
    email_hash      text        NOT NULL,
    status          text        NOT NULL DEFAULT 'sending'
        CHECK (status IN ('sending', 'sent', 'failed', 'skipped')),
    attempts        integer     NOT NULL DEFAULT 1,
    message_id      text,
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (campaign_uuid, subscriber_uuid)
);

CREATE INDEX messenger_sends_recent_idx
    ON messenger_sends (status, updated_at DESC);
