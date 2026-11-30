BEGIN;
CREATE TABLE private.participant_credentials (
    user_id text PRIMARY KEY REFERENCES app.participants(user_id),
    password_hash text NOT NULL,
    failed_attempts integer NOT NULL DEFAULT 0 CHECK(failed_attempts>=0),
    locked_until timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE private.participant_credentials ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON private.participant_credentials FROM PUBLIC,anon,authenticated;
COMMIT;
