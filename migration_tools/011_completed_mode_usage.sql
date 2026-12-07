-- Requires 010. Keep previous start/answer events unchanged.
BEGIN;
ALTER TABLE experiment.usage_tracking ADD COLUMN IF NOT EXISTS completion_started_at timestamptz NOT NULL DEFAULT now();
CREATE TABLE IF NOT EXISTS experiment.completed_usage (
 user_id text NOT NULL REFERENCES app.participants(user_id),
 kind text NOT NULL CHECK(kind IN ('news_answer','dialogue_session')),
 session_id text NOT NULL, target_id text NOT NULL DEFAULT '',
 completed_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(user_id,kind,session_id,target_id)
);
ALTER TABLE experiment.completed_usage ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON experiment.completed_usage FROM PUBLIC,anon,authenticated;
COMMIT;
