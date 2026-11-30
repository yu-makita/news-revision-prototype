-- 訂正の必須保存と同じトランザクションで登録する永続outbox。本番適用は別途承認。
BEGIN;
CREATE TABLE private.correction_jobs (
    job_id uuid PRIMARY KEY,
    sequence_no bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    user_id text NOT NULL REFERENCES app.participants(user_id),
    kind text NOT NULL CHECK(kind IN ('rag_sync','common_extract')),
    request_key text NOT NULL,
    correction_id text,
    revision_id text,
    status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','retry','succeeded','dead')),
    attempts integer NOT NULL DEFAULT 0 CHECK(attempts>=0),
    available_at timestamptz NOT NULL DEFAULT now(),
    lease_token uuid,
    lease_until timestamptz,
    last_error_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE(user_id,kind,request_key),
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_identities(user_id,correction_id),
    CHECK ((correction_id IS NULL) = (revision_id IS NULL))
);
CREATE TABLE private.correction_job_leases (
    user_id text PRIMARY KEY REFERENCES app.participants(user_id),
    lease_token uuid,
    lease_until timestamptz
);
CREATE INDEX correction_jobs_ready ON private.correction_jobs(status,available_at,sequence_no)
    WHERE status NOT IN ('succeeded','dead');
CREATE INDEX correction_jobs_user ON private.correction_jobs(user_id,sequence_no);
ALTER TABLE private.correction_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.correction_job_leases ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON private.correction_jobs,private.correction_job_leases FROM PUBLIC,anon,authenticated;
REVOKE ALL ON SEQUENCE private.correction_jobs_sequence_no_seq FROM PUBLIC,anon,authenticated;
COMMIT;
