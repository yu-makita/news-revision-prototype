-- 承認後だけ適用する追加DDL。既存app/private/ragの表・原本には触れない。
BEGIN;
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;
DO $$ BEGIN
  IF (SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
      WHERE e.extname='vector') <> 'extensions' THEN
    RAISE EXCEPTION 'vector extension schema requires explicit review';
  END IF;
END $$;

CREATE TABLE rag.pinecone_imports (
    batch_id uuid PRIMARY KEY, manifest_hash text UNIQUE NOT NULL,
    source_index text NOT NULL, source_count bigint NOT NULL CHECK(source_count>=0),
    manifest jsonb NOT NULL, verified_report jsonb,
    status text NOT NULL CHECK(status IN ('archived','verified','active')),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE rag.pinecone_archive (
    batch_id uuid NOT NULL REFERENCES rag.pinecone_imports,
    namespace text NOT NULL, record_id text NOT NULL,
    user_id text, memory_type text, dimension integer NOT NULL CHECK(dimension>0),
    metadata jsonb NOT NULL, source_vector extensions.vector NOT NULL, vector_bytes bytea NOT NULL,
    sparse_values jsonb, record_hash text NOT NULL, vector_hash text NOT NULL,
    PRIMARY KEY(batch_id,namespace,record_id),
    CHECK(extensions.vector_dims(source_vector)=dimension),
    CHECK(octet_length(vector_bytes)=4*dimension)
);
CREATE TABLE rag.pgvector_memories (
    -- 未登録の旧ownerも原IDのまま保持する。架空の参加者を作らない。
    memory_key uuid PRIMARY KEY, user_id text NOT NULL,
    memory_id text NOT NULL, UNIQUE(user_id,memory_id), UNIQUE(user_id,memory_key)
);
CREATE TABLE rag.pgvector_versions (
    version_id uuid PRIMARY KEY, memory_key uuid NOT NULL, user_id text NOT NULL,
    profile_id uuid NOT NULL REFERENCES rag.embedding_profiles,
    parent_version_id uuid, memory_type text NOT NULL, text_content text NOT NULL,
    metadata jsonb NOT NULL, embedding extensions.vector(1024),
    content_hash text NOT NULL, tombstoned boolean NOT NULL DEFAULT false,
    source_batch uuid REFERENCES rag.pinecone_imports,
    source_namespace text, source_record_id text, source_record_hash text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(user_id,memory_key,version_id),
    FOREIGN KEY(user_id,memory_key) REFERENCES rag.pgvector_memories(user_id,memory_key),
    FOREIGN KEY(user_id,memory_key,parent_version_id)
        REFERENCES rag.pgvector_versions(user_id,memory_key,version_id),
    CHECK((metadata->>'user_id') IS NOT DISTINCT FROM user_id),
    CHECK((metadata->>'memory_type') IS NOT DISTINCT FROM memory_type),
    CHECK((metadata->>'text') IS NOT DISTINCT FROM text_content),
    CHECK(tombstoned=(embedding IS NULL))
);
CREATE TABLE rag.pgvector_heads (
    user_id text NOT NULL, memory_key uuid NOT NULL, current_version_id uuid NOT NULL,
    lock_version bigint NOT NULL DEFAULT 0, PRIMARY KEY(user_id,memory_key),
    FOREIGN KEY(user_id,memory_key,current_version_id)
        REFERENCES rag.pgvector_versions(user_id,memory_key,version_id)
);
CREATE TABLE rag.pgvector_backend (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    active_batch uuid REFERENCES rag.pinecone_imports,
    active_profile_id uuid REFERENCES rag.embedding_profiles,
    activated_at timestamptz
);
INSERT INTO rag.pgvector_backend(singleton) VALUES(true);
CREATE INDEX pgvector_owner_versions ON rag.pgvector_versions(user_id,memory_type,profile_id);
CREATE INDEX pgvector_archive_user ON rag.pinecone_archive(batch_id,user_id,memory_type);

-- 候補の資格はベクトル側の自己申告ではなく、PostgreSQLの現在版と確認状態で判定する。
CREATE VIEW rag.pgvector_searchable WITH(security_invoker=true) AS
SELECT m.memory_id,v.*
FROM rag.pgvector_memories m JOIN rag.pgvector_heads h USING(user_id,memory_key)
JOIN rag.pgvector_versions v ON v.user_id=h.user_id AND v.memory_key=h.memory_key
 AND v.version_id=h.current_version_id
WHERE NOT v.tombstoned
AND EXISTS (SELECT 1 FROM app.participants p WHERE p.user_id=v.user_id)
AND (
 v.memory_type='selection'
 OR (v.memory_type IN ('correction','dialogue_correction','style_correction')
   AND v.metadata->>'schema_version'='2' AND EXISTS (
    SELECT 1 FROM app.current_corrections c
    WHERE c.user_id=v.user_id AND c.correction_id=v.metadata->>'correction_id'
      AND c.current_revision_id=COALESCE(v.metadata->>'revision_id',v.metadata->>'correction_revision_id')
      AND c.current_fields->>'final_type'<>'unknown'
      AND ((c.current_fields->>'final_type'='style' AND v.memory_type='style_correction')
        OR (c.current_fields->>'final_type' IN ('value','content','news_opinion')
            AND v.memory_type IN ('correction','dialogue_correction')))))
 OR (v.memory_type='individual_value' AND v.metadata->>'schema_version'='2' AND EXISTS (
    SELECT 1 FROM app.current_individual_values i
    WHERE i.user_id=v.user_id AND i.individual_value_id=v.metadata->>'individual_value_id'
      AND i.correction_id=v.metadata->>'correction_id'
      AND i.correction_revision_id=v.metadata->>'correction_revision_id'
      AND i.confirmation_status=v.metadata->>'confirmation_status'))
);

ALTER TABLE rag.pinecone_imports ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.pinecone_archive ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.pgvector_memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.pgvector_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.pgvector_heads ENABLE ROW LEVEL SECURITY;
ALTER TABLE rag.pgvector_backend ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON rag.pinecone_imports,rag.pinecone_archive,rag.pgvector_memories,
 rag.pgvector_versions,rag.pgvector_heads,rag.pgvector_backend FROM PUBLIC,anon,authenticated;
REVOKE ALL ON rag.pgvector_searchable FROM PUBLIC,anon,authenticated;
-- アプリのサーバー用DB接続のみ使用。クライアントへ生ベクトルや移行監査を公開しない。
COMMIT;
