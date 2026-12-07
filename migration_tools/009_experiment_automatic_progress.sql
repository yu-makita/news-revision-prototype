-- Apply only after 007. Existing runs/evaluations are not modified.
BEGIN;
CREATE TABLE IF NOT EXISTS experiment.automatic_runs (
  user_id text PRIMARY KEY REFERENCES app.participants(user_id),
  experiment_id uuid NOT NULL UNIQUE REFERENCES experiment.runs(experiment_id),
  created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE experiment.automatic_runs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON experiment.automatic_runs FROM PUBLIC, anon, authenticated;
CREATE TABLE IF NOT EXISTS experiment.learning_steps (
  experiment_id uuid NOT NULL REFERENCES experiment.runs(experiment_id),
  step integer NOT NULL CHECK(step BETWEEN 1 AND 10),
  session_id text NOT NULL UNIQUE,
  data jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(data)='object'),
  correction_id text UNIQUE,
  revision integer NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(experiment_id,step)
);
ALTER TABLE experiment.learning_steps ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON experiment.learning_steps FROM PUBLIC, anon, authenticated;
COMMIT;
