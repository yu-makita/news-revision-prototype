-- Sheets全量保存・移行用。実行は未承認。Supabase PostgreSQL用。
-- この段階ではアプリの保存RPC・Auth対応付け・Pinecone同期を有効化しない。
-- 既存オブジェクトと衝突した場合は停止する（DROP/上書き/IF NOT EXISTSなし）。
BEGIN;
CREATE SCHEMA private;
CREATE SCHEMA app;
CREATE SCHEMA rag;
REVOKE ALL ON SCHEMA private, app, rag FROM PUBLIC, anon, authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA private REVOKE ALL ON TABLES FROM PUBLIC, anon, authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA app REVOKE ALL ON TABLES FROM PUBLIC, anon, authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA rag REVOKE ALL ON TABLES FROM PUBLIC, anon, authenticated;

CREATE TABLE private.migration_batches (
    batch_id uuid PRIMARY KEY, manifest_json text NOT NULL, manifest_hash text NOT NULL,
    report_json text NOT NULL, imported_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE private.migration_source_files (
    batch_id uuid NOT NULL REFERENCES private.migration_batches,
    file_name text NOT NULL, sha256 text NOT NULL, payload bytea NOT NULL,
    PRIMARY KEY(batch_id,file_name)
);
CREATE TABLE private.migration_raw_rows (
    raw_row_id uuid PRIMARY KEY, batch_id uuid NOT NULL REFERENCES private.migration_batches,
    sheet_name text NOT NULL, row_number bigint NOT NULL CHECK(row_number >= 1),
    headers_json text NOT NULL, cells_json text NOT NULL, row_hash text NOT NULL,
    UNIQUE(batch_id,sheet_name,row_number)
);
CREATE TABLE private.migration_issues (
    issue_id uuid PRIMARY KEY, batch_id uuid NOT NULL REFERENCES private.migration_batches,
    sheet_name text NOT NULL, row_number bigint NOT NULL, code text NOT NULL,
    severity text NOT NULL, details_json text NOT NULL
);
-- 原本JSONはtext（JSON文字列中の\u0000も保持可能）、元ファイルはbyteaでも保全。
CREATE TABLE app.participants (
    "user_id" text NOT NULL,
    "created_at" text,
    "age" text,
    "gender" text,
    "occupation" text,
    "prefecture" text,
    "interests" text,
    "extraversion" text,
    "agreeableness" text,
    "conscientiousness" text,
    "emotionality" text,
    "creativity" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id)
);
CREATE TABLE app.correction_identities (
    user_id text NOT NULL REFERENCES app.participants,
    correction_id text NOT NULL, raw_row_id uuid NOT NULL REFERENCES private.migration_raw_rows,
    PRIMARY KEY(user_id,correction_id)
);
CREATE TABLE app.news_presentations (
    "user_id" text NOT NULL,
    "news_id" text,
    "shown_at" text,
    "session_id" text,
    "title" text,
    "category" text,
    "source" text,
    "url" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    event_id uuid PRIMARY KEY,
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id)
);
CREATE TABLE app.news_selection_events (
    "session_id" text,
    "user_id" text NOT NULL,
    "created_at" text,
    "recommended_news_id" text,
    "selected_news_id" text,
    "none_selected" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    event_id uuid PRIMARY KEY,
    UNIQUE(user_id,session_id,event_id),
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id)
);
CREATE TABLE app.news_opinion_records (
    "correction_id" text NOT NULL,
    "user_id" text NOT NULL,
    "session_id" text,
    "news_id" text,
    "created_at" text,
    "opinion_candidates_json" text,
    "ai_predicted_index" text,
    "ai_predicted_opinion" text,
    "user_selected_index" text,
    "user_selected_opinion" text,
    "correction_text" text,
    "ai_generated_opinion" text,
    "user_final_opinion" text,
    "ai_difference_reason" text,
    "user_final_difference_reason" text,
    "prediction_matched" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,correction_id),
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id),
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_identities(user_id,correction_id)
);
CREATE TABLE app.value_feedback (
    "feedback_id" text NOT NULL,
    "correction_id" text,
    "user_id" text NOT NULL,
    "hypothesis_index" text,
    "ai_hypothesis" text,
    "user_rating" text,
    "user_correction" text,
    "created_at" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,feedback_id),
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id),
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_identities(user_id,correction_id)
);
CREATE TABLE app.daily_news (
    "batch_date" text NOT NULL,
    "news_id" text NOT NULL,
    "category" text,
    "title" text,
    "url" text,
    "source" text,
    "summary" text,
    "ai_summary" text,
    "published_at" text,
    "fetched_at" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    event_id uuid PRIMARY KEY,
    UNIQUE(batch_date,news_id)
);
CREATE TABLE app.correction_evidence (
    "correction_id" text NOT NULL,
    "user_id" text NOT NULL,
    "source_type" text,
    "session_id" text,
    "news_id" text,
    "msg_id" text,
    "context_title" text,
    "context_text" text,
    "original_ai_text" text,
    "user_corrected_text" text,
    "user_reason" text,
    "created_at" text,
    "selected_opinion_id" text,
    "selected_opinion_text" text,
    "has_user_correction" text,
    "prediction_matched" text,
    "user_final_opinion" text,
    "ai_difference_reason" text,
    "user_final_difference_reason" text,
    "previous_message" text,
    "partner_id" text,
    "schema_version" text,
    "pinecone_record_id" text,
    "pinecone_sync_status" text,
    "sync_error" text,
    "selected_type" text,
    "final_type" text,
    "updated_at" text,
    "input_kind" text,
    "revision_id" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,correction_id),
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id),
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_identities(user_id,correction_id)
);
CREATE TABLE app.individual_values (
    "individual_value_id" text NOT NULL,
    "user_id" text NOT NULL,
    "feedback_id" text,
    "correction_id" text,
    "source_type" text,
    "context_title" text,
    "context_text" text,
    "ai_hypothesis" text,
    "user_rating" text,
    "user_correction" text,
    "value_text" text,
    "condition_text" text,
    "evidence_ids" text,
    "confirmation_status" text,
    "created_at" text,
    "updated_at" text,
    "condition_status" text,
    "value_origin" text,
    "original_confirmation_status" text,
    "generalized_text" text,
    "generalization_status" text,
    "schema_version" text,
    "pinecone_record_id" text,
    "pinecone_sync_status" text,
    "sync_error" text,
    "correction_revision_id" text,
    "final_type" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,individual_value_id),
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id),
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_identities(user_id,correction_id)
);
CREATE TABLE app.common_values (
    "common_value_id" text NOT NULL,
    "user_id" text NOT NULL,
    "value_text" text,
    "contexts" text,
    "evidence_ids" text,
    "evidence_count" text,
    "confirmation_status" text,
    "created_at" text,
    "updated_at" text,
    "ai_value_text" text,
    "extraction_key" text,
    "latest_feedback_id" text,
    "schema_version" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,common_value_id),
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id)
);
CREATE TABLE app.common_value_feedback (
    "common_feedback_id" text NOT NULL,
    "common_value_id" text,
    "user_id" text NOT NULL,
    "ai_hypothesis" text,
    "user_rating" text,
    "user_correction" text,
    "value_text" text,
    "confirmation_status" text,
    "created_at" text,
    "schema_version" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,common_feedback_id),
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id),
    FOREIGN KEY(user_id,common_value_id) REFERENCES app.common_values(user_id,common_value_id),
    UNIQUE(user_id,common_value_id,common_feedback_id)
);
CREATE TABLE app.correction_revisions (
    "revision_id" text NOT NULL,
    "correction_id" text,
    "user_id" text NOT NULL,
    "parent_revision_id" text,
    "revision_number" text,
    "selected_type" text,
    "final_type" text,
    "user_corrected_text" text,
    "input_kind" text,
    "user_final_opinion" text,
    "user_reason" text,
    "created_at" text,
    "updated_at" text,
    "confirmed_value" text,
    "schema_version" text,
    "pinecone_record_id" text,
    "pinecone_sync_status" text,
    "sync_error" text,
    raw_row_id uuid UNIQUE NOT NULL REFERENCES private.migration_raw_rows,
    import_batch_id uuid NOT NULL REFERENCES private.migration_batches,
    source_ordinal bigint NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(user_id,revision_id),
    FOREIGN KEY(user_id) REFERENCES app.participants(user_id),
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_identities(user_id,correction_id)
);

CREATE TABLE app.correction_versions (
    version_id uuid PRIMARY KEY, user_id text NOT NULL, correction_id text NOT NULL,
    runtime_revision_id text NOT NULL, parent_version_id uuid,
    sequence_no bigint NOT NULL CHECK(sequence_no >= 0),
    source_raw_row_id uuid NOT NULL REFERENCES private.migration_raw_rows,
    derived_initial boolean NOT NULL, effective_fields text NOT NULL,
    UNIQUE(user_id,runtime_revision_id), UNIQUE(user_id,correction_id,version_id),
    UNIQUE(user_id,correction_id,sequence_no),
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_evidence(user_id,correction_id),
    FOREIGN KEY(user_id,correction_id,parent_version_id)
        REFERENCES app.correction_versions(user_id,correction_id,version_id)
);
CREATE TABLE app.correction_heads (
    user_id text NOT NULL, correction_id text NOT NULL, current_version_id uuid NOT NULL,
    lock_version bigint NOT NULL DEFAULT 0, PRIMARY KEY(user_id,correction_id),
    FOREIGN KEY(user_id,correction_id,current_version_id)
        REFERENCES app.correction_versions(user_id,correction_id,version_id)
);
CREATE TABLE app.common_value_heads (
    user_id text NOT NULL, common_value_id text NOT NULL, latest_feedback_id text NOT NULL,
    lock_version bigint NOT NULL DEFAULT 0, PRIMARY KEY(user_id,common_value_id),
    FOREIGN KEY(user_id,common_value_id) REFERENCES app.common_values(user_id,common_value_id),
    FOREIGN KEY(user_id,common_value_id,latest_feedback_id)
        REFERENCES app.common_value_feedback(user_id,common_value_id,common_feedback_id)
);
CREATE TABLE private.participant_auth_links (
    user_id text PRIMARY KEY REFERENCES app.participants(user_id),
    auth_user_id uuid UNIQUE NOT NULL REFERENCES auth.users(id),
    verified_at timestamptz NOT NULL, verified_by uuid
);
CREATE TABLE app.avatar_sharing_grants (
    grant_id uuid PRIMARY KEY, owner_user_id text NOT NULL REFERENCES app.participants,
    viewer_user_id text NOT NULL REFERENCES app.participants, scope jsonb NOT NULL,
    granted_at timestamptz NOT NULL, revoked_at timestamptz
);
CREATE TABLE app.news_articles (
    news_id text PRIMARY KEY, url text, origin_raw_row_id uuid NOT NULL REFERENCES private.migration_raw_rows
);
CREATE TABLE app.news_sessions (
    user_id text NOT NULL REFERENCES app.participants, session_id text NOT NULL,
    internal_session_id uuid UNIQUE NOT NULL, created_at_raw text,
    PRIMARY KEY(user_id,session_id)
);
CREATE TABLE app.news_session_heads (
    user_id text NOT NULL, session_id text NOT NULL, selection_event_id uuid NOT NULL,
    lock_version bigint NOT NULL DEFAULT 0, PRIMARY KEY(user_id,session_id),
    FOREIGN KEY(user_id,session_id) REFERENCES app.news_sessions,
    FOREIGN KEY(user_id,session_id,selection_event_id)
        REFERENCES app.news_selection_events(user_id,session_id,event_id)
);
CREATE TABLE app.individual_value_evidence (
    user_id text NOT NULL, individual_value_id text NOT NULL, source_position integer NOT NULL,
    correction_id text NOT NULL, version_id uuid,
    PRIMARY KEY(user_id,individual_value_id,source_position),
    FOREIGN KEY(user_id,individual_value_id) REFERENCES app.individual_values,
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_identities,
    FOREIGN KEY(user_id,correction_id,version_id) REFERENCES app.correction_versions(user_id,correction_id,version_id)
);
-- 旧評価IDの原値と実在評価への解決結果を分離する。未解決でも個別価値観を保持する。
CREATE TABLE app.individual_value_feedback_links (
    user_id text NOT NULL, individual_value_id text NOT NULL,
    legacy_feedback_id_raw text, matched_feedback_id text,
    resolution_status text NOT NULL CHECK(resolution_status IN
        ('matched','unresolved_legacy_reference','revision_derived','no_reference')),
    PRIMARY KEY(user_id,individual_value_id),
    FOREIGN KEY(user_id,individual_value_id) REFERENCES app.individual_values,
    FOREIGN KEY(user_id,matched_feedback_id) REFERENCES app.value_feedback(user_id,feedback_id),
    CHECK((resolution_status='matched') = (matched_feedback_id IS NOT NULL))
);
-- 複数の選択イベントは正常な履歴であり、現在選択の判定だけを保留する。
CREATE TABLE app.news_selection_resolutions (
    user_id text NOT NULL, session_id text NOT NULL, event_count integer NOT NULL,
    resolution_status text NOT NULL CHECK(resolution_status IN ('unique','ambiguous_history')),
    PRIMARY KEY(user_id,session_id), FOREIGN KEY(user_id,session_id) REFERENCES app.news_sessions,
    CHECK((resolution_status='unique' AND event_count=1)
       OR (resolution_status='ambiguous_history' AND event_count>1))
);
CREATE TABLE app.common_value_evidence (
    user_id text NOT NULL, common_value_id text NOT NULL, source_position integer NOT NULL,
    correction_id text NOT NULL, version_id uuid, context_title text, context_text text,
    PRIMARY KEY(user_id,common_value_id,source_position),
    FOREIGN KEY(user_id,common_value_id) REFERENCES app.common_values,
    FOREIGN KEY(user_id,correction_id) REFERENCES app.correction_identities,
    FOREIGN KEY(user_id,correction_id,version_id) REFERENCES app.correction_versions(user_id,correction_id,version_id)
);
CREATE TABLE rag.documents (
    document_id uuid PRIMARY KEY, user_id text NOT NULL REFERENCES app.participants,
    source_kind text NOT NULL, source_id text NOT NULL, version_id uuid,
    memory_type text NOT NULL, text_content text NOT NULL, content_hash text NOT NULL,
    renderer_version text NOT NULL, legacy_record_id text, legacy_namespace text,
    metadata jsonb NOT NULL, desired_generation bigint NOT NULL,
    UNIQUE(user_id,document_id)
);
CREATE TABLE rag.outbox (
    event_id uuid PRIMARY KEY, user_id text NOT NULL, document_id uuid NOT NULL,
    backend text NOT NULL, generation bigint NOT NULL, payload_hash text NOT NULL,
    status text NOT NULL, attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz, lease_until timestamptz, last_error text,
    FOREIGN KEY(user_id,document_id) REFERENCES rag.documents(user_id,document_id),
    UNIQUE(backend,document_id,generation)
);
CREATE TABLE rag.sync_receipts (
    backend text NOT NULL, document_id uuid NOT NULL REFERENCES rag.documents,
    generation bigint NOT NULL, content_hash text NOT NULL, synced_at timestamptz, error text,
    PRIMARY KEY(backend,document_id,generation)
);
CREATE TABLE rag.embedding_profiles (
    profile_id uuid PRIMARY KEY, provider text NOT NULL, model text NOT NULL,
    model_revision text, dimensions integer NOT NULL, configuration jsonb NOT NULL,
    configuration_hash text UNIQUE NOT NULL
);
CREATE INDEX news_presentations_owner_session ON app.news_presentations(user_id,session_id,source_ordinal);
CREATE INDEX news_selection_owner_session ON app.news_selection_events(user_id,session_id,source_ordinal);
CREATE INDEX individual_values_owner_correction ON app.individual_values(user_id,correction_id,correction_revision_id,confirmation_status);
CREATE INDEX common_feedback_owner ON app.common_value_feedback(user_id,common_value_id,source_ordinal);
CREATE INDEX revisions_owner ON app.correction_revisions(user_id,correction_id,source_ordinal);
CREATE INDEX outbox_pending ON rag.outbox(status,next_attempt_at) WHERE status IN ('pending','retry');
CREATE INDEX outbox_lease ON rag.outbox(lease_until) WHERE status='processing';

-- 本人IDだけを解決する関数。Auth対応付けは今回自動作成しない。
CREATE FUNCTION private.current_participant_id() RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$ SELECT user_id FROM private.participant_auth_links WHERE auth_user_id = auth.uid() $$;
REVOKE ALL ON FUNCTION private.current_participant_id() FROM PUBLIC;
GRANT USAGE ON SCHEMA private, app TO authenticated;
GRANT EXECUTE ON FUNCTION private.current_participant_id() TO authenticated;
-- 原本表へのクライアント書込権限は付与しない。保存RPCは別段階。

-- 現在版を原本と区別して読み出すビュー。呼出本人のRLSを維持する。
CREATE VIEW app.current_corrections WITH (security_invoker = true) AS
SELECT e.*, v.runtime_revision_id AS current_revision_id,
       v.effective_fields::jsonb AS current_fields, v.version_id AS current_version_id
FROM app.correction_evidence e
JOIN app.correction_heads h USING(user_id,correction_id)
JOIN app.correction_versions v ON v.user_id=h.user_id AND v.correction_id=h.correction_id
 AND v.version_id=h.current_version_id;
CREATE VIEW app.current_individual_values WITH (security_invoker = true) AS
SELECT i.* FROM app.individual_values i
JOIN app.current_corrections c USING(user_id,correction_id)
WHERE i.correction_revision_id=c.current_revision_id
 AND i.confirmation_status IN ('confirmed','confirmed_user_text')
 AND (i.final_type='value' OR (i.source_type='news' AND i.final_type='news_opinion'))
 AND (c.current_fields->>'final_type'='value' OR
      (c.source_type='news' AND c.current_fields->>'final_type'='news_opinion'));
CREATE VIEW app.current_common_values WITH (security_invoker = true) AS
SELECT c.* FROM app.common_values c
JOIN app.common_value_heads h USING(user_id,common_value_id)
JOIN app.common_value_feedback f ON f.user_id=h.user_id AND f.common_value_id=h.common_value_id
 AND f.common_feedback_id=h.latest_feedback_id
WHERE c.latest_feedback_id=h.latest_feedback_id
 AND c.confirmation_status IN ('confirmed','confirmed_user_text')
 AND f.confirmation_status=c.confirmation_status AND f.value_text=c.value_text
 AND (SELECT count(DISTINCT e.correction_id) FROM app.common_value_evidence e
      WHERE e.user_id=c.user_id AND e.common_value_id=c.common_value_id) >= 2
 AND (SELECT count(*) FROM app.common_value_evidence e
      WHERE e.user_id=c.user_id AND e.common_value_id=c.common_value_id)
       =jsonb_array_length(COALESCE(NULLIF(c.evidence_ids,''),'[]')::jsonb)
 AND (SELECT count(DISTINCT e.correction_id) FROM app.common_value_evidence e
      WHERE e.user_id=c.user_id AND e.common_value_id=c.common_value_id)
       =jsonb_array_length(COALESCE(NULLIF(c.evidence_ids,''),'[]')::jsonb)
 AND NOT EXISTS (
    SELECT 1 FROM app.common_value_evidence e
    LEFT JOIN app.current_corrections x ON x.user_id=e.user_id AND x.correction_id=e.correction_id
    WHERE e.user_id=c.user_id AND e.common_value_id=c.common_value_id
      AND (x.current_version_id IS NULL OR e.version_id IS DISTINCT FROM x.current_version_id
       OR NOT COALESCE((x.current_fields->>'final_type'='value'
          OR (x.source_type='news' AND x.current_fields->>'final_type'='news_opinion')),false))
 );
GRANT SELECT ON app.current_corrections, app.current_individual_values, app.current_common_values TO authenticated;
ALTER TABLE app.participants ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.participants FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.participants TO authenticated;
ALTER TABLE app.news_presentations ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.news_presentations FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.news_presentations TO authenticated;
ALTER TABLE app.news_selection_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.news_selection_events FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.news_selection_events TO authenticated;
ALTER TABLE app.news_opinion_records ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.news_opinion_records FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.news_opinion_records TO authenticated;
ALTER TABLE app.value_feedback ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.value_feedback FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.value_feedback TO authenticated;
ALTER TABLE app.daily_news ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.daily_news FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL);
GRANT SELECT ON app.daily_news TO authenticated;
ALTER TABLE app.correction_evidence ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.correction_evidence FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.correction_evidence TO authenticated;
ALTER TABLE app.individual_values ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.individual_values FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.individual_values TO authenticated;
ALTER TABLE app.common_values ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.common_values FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.common_values TO authenticated;
ALTER TABLE app.common_value_feedback ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.common_value_feedback FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.common_value_feedback TO authenticated;
ALTER TABLE app.correction_revisions ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.correction_revisions FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.correction_revisions TO authenticated;
ALTER TABLE app.correction_identities ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.correction_identities FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.correction_identities TO authenticated;
ALTER TABLE app.correction_versions ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.correction_versions FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.correction_versions TO authenticated;
ALTER TABLE app.correction_heads ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.correction_heads FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.correction_heads TO authenticated;
ALTER TABLE app.common_value_heads ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.common_value_heads FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.common_value_heads TO authenticated;
ALTER TABLE app.news_sessions ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.news_sessions FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.news_sessions TO authenticated;
ALTER TABLE app.news_session_heads ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.news_session_heads FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.news_session_heads TO authenticated;
ALTER TABLE app.individual_value_evidence ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.individual_value_evidence FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.individual_value_evidence TO authenticated;
ALTER TABLE app.common_value_evidence ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.common_value_evidence FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.common_value_evidence TO authenticated;
ALTER TABLE app.individual_value_feedback_links ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.individual_value_feedback_links FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.individual_value_feedback_links TO authenticated;
ALTER TABLE app.news_selection_resolutions ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_read ON app.news_selection_resolutions FOR SELECT TO authenticated USING (auth.uid() IS NOT NULL AND user_id = private.current_participant_id());
GRANT SELECT ON app.news_selection_resolutions TO authenticated;
ALTER TABLE private.migration_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.migration_source_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.migration_raw_rows ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.migration_issues ENABLE ROW LEVEL SECURITY;
ALTER TABLE private.participant_auth_links ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.avatar_sharing_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.news_articles ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.sync_receipts ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.embedding_profiles ENABLE ROW LEVEL SECURITY;
-- pgvector・検索RPC・書込RPCは本移行の次段階。ここでは有効化しない。
COMMIT;
