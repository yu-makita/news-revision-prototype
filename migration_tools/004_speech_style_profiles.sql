-- Independent of legacy participant columns and correction/value/RAG records.
BEGIN;
CREATE TABLE app.speech_style_profiles (
    user_id text PRIMARY KEY REFERENCES app.participants(user_id),
    profile jsonb NOT NULL DEFAULT '{"version":1,"preset_id":"neutral"}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (jsonb_typeof(profile) = 'object'),
    CHECK (profile ? 'version' AND profile->>'version' = '1'),
    CHECK (profile ? 'preset_id' AND profile->>'preset_id' IN
        ('neutral','polite','frank','crude','dialect','feminine'))
);
ALTER TABLE app.speech_style_profiles ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON app.speech_style_profiles FROM PUBLIC, anon, authenticated;
COMMENT ON TABLE app.speech_style_profiles IS
    'Explicit expression-only initial presets. Versioned profile permits future extensions; no automatic learning.';
COMMIT;
