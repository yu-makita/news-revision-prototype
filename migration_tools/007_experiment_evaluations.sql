-- Evaluation records are NEVER sources for app values, RAG, or correction jobs.
BEGIN;
CREATE SCHEMA experiment;
REVOKE ALL ON SCHEMA experiment FROM PUBLIC, anon, authenticated;
CREATE TABLE experiment.runs (
    experiment_id uuid PRIMARY KEY,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 160),
    user_id text NOT NULL REFERENCES app.participants(user_id),
    started_at timestamptz NOT NULL,
    baseline_corrections integer NOT NULL CHECK (baseline_corrections >= 0),
    memo text NOT NULL DEFAULT '',
    conditions jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE experiment.checkpoints (
    experiment_id uuid NOT NULL REFERENCES experiment.runs(experiment_id),
    checkpoint text NOT NULL CHECK(checkpoint IN ('T0','T1','T2','T3')),
    correction_count integer NOT NULL CHECK(correction_count >= 0),
    count_source text NOT NULL,
    snapshot jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (experiment_id,checkpoint)
);
CREATE TABLE experiment.evaluations (
    evaluation_id uuid PRIMARY KEY,
    experiment_id uuid NOT NULL,
    checkpoint text NOT NULL,
    evaluation_type text NOT NULL CHECK(evaluation_type IN ('news','dialogue')),
    slot integer NOT NULL,
    news_id text,
    data jsonb NOT NULL CHECK(jsonb_typeof(data)='object'),
    completed boolean NOT NULL DEFAULT false,
    revision integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY(experiment_id,checkpoint) REFERENCES experiment.checkpoints(experiment_id,checkpoint),
    UNIQUE(experiment_id,checkpoint,evaluation_type,slot),
    CHECK((evaluation_type='news' AND slot BETWEEN 1 AND 5) OR
          (evaluation_type='dialogue' AND slot BETWEEN 1 AND 3))
);
CREATE INDEX evaluations_news_id ON experiment.evaluations(news_id);
CREATE INDEX runs_participant ON experiment.runs(user_id);
ALTER TABLE experiment.runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiment.checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE experiment.evaluations ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ALL TABLES IN SCHEMA experiment FROM PUBLIC, anon, authenticated;
COMMIT;
