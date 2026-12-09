-- Record consent/eligibility skips separately from SMTP or messenger failures.
-- Apply after 001_messenger_and_delivery_status.sql and
-- 002_delivery_outcomes.sql, before deploying the application.
--
-- Run this file separately because the newly added enum value must be
-- committed before the application can use it.

ALTER TYPE issue_status ADD VALUE IF NOT EXISTS 'skipped';

ALTER TABLE messenger_sends
    DROP CONSTRAINT IF EXISTS messenger_sends_status_check;

ALTER TABLE messenger_sends
    ADD CONSTRAINT messenger_sends_status_check
    CHECK (status IN ('sending', 'sent', 'failed', 'skipped'));
