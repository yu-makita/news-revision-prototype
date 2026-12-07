-- Additive migration. Requires 001-007 and 009; keep existing runs unchanged.
BEGIN;
CREATE TABLE IF NOT EXISTS experiment.usage_tracking (
 singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), started_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO experiment.usage_tracking(singleton) VALUES(true) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS experiment.normal_usage (
 user_id text NOT NULL REFERENCES app.participants(user_id),
 kind text NOT NULL CHECK(kind IN ('news_answer','dialogue_session')),
 session_id text NOT NULL, target_id text NOT NULL DEFAULT '', created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(user_id,kind,session_id,target_id)
);
CREATE TABLE IF NOT EXISTS experiment.evaluation_runs (
 user_id text PRIMARY KEY REFERENCES app.participants(user_id),
 experiment_id uuid NOT NULL UNIQUE REFERENCES experiment.runs(experiment_id),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS experiment.evaluation_imports (
 evaluation_id uuid PRIMARY KEY REFERENCES experiment.evaluations(evaluation_id),
 experiment_id uuid NOT NULL REFERENCES experiment.runs(experiment_id),
 user_id text NOT NULL REFERENCES app.participants(user_id),
 checkpoint text NOT NULL CHECK(checkpoint IN ('T0','T1','T2','T3')),
 correction_id text NOT NULL UNIQUE,
 job_id uuid NOT NULL UNIQUE REFERENCES private.correction_jobs(job_id),
 synced_at timestamptz,
 imported_at timestamptz NOT NULL DEFAULT now(), progress jsonb NOT NULL,
 payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),
 FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_evidence(user_id,correction_id)
);
CREATE INDEX IF NOT EXISTS normal_usage_participant_date ON experiment.normal_usage(user_id,created_at);
CREATE INDEX IF NOT EXISTS evaluation_imports_participant ON experiment.evaluation_imports(user_id,imported_at);
ALTER TABLE experiment.usage_tracking ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiment.normal_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiment.evaluation_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiment.evaluation_imports ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON experiment.usage_tracking,experiment.normal_usage,experiment.evaluation_runs,experiment.evaluation_imports FROM PUBLIC,anon,authenticated;
COMMIT;
