-- Anonymous ID recovery only. No names, ages, IPs or participant IDs are stored.
-- Shared cap: 5 lookups per 15 minutes across ALL sessions/processes.
BEGIN;
CREATE TABLE private.participant_id_recovery_limit (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    window_started_at timestamptz NOT NULL DEFAULT now(),
    attempts integer NOT NULL DEFAULT 0 CHECK(attempts >= 0)
);
INSERT INTO private.participant_id_recovery_limit(singleton) VALUES(true);
ALTER TABLE private.participant_id_recovery_limit ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON private.participant_id_recovery_limit FROM PUBLIC,anon,authenticated;
COMMIT;
