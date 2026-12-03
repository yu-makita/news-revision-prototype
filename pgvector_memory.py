"""PostgreSQLだけで実行する版付きRAG保存・更新・削除・検索。Pinecone依存なし。"""
from performance_metrics import Span, timed
import hashlib
import json
import uuid

from postgres_storage import PostgresDatabase
from vector_embeddings import create_embedder, encode_for_user, canonical, profile_id, validated_vector
from vector_filters import compile_filter
from rag_diagnostics import diagnostic_step


# ユーザーと記憶IDから安定した内部UUIDを作る関数
def memory_key(user_id, memory_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, canonical(['pgvector-memory', user_id, memory_id])))


# 本文とメタデータを変更せず内容照合用ハッシュを生成する関数
def content_hash(metadata, deleted=False):
    return hashlib.sha256(canonical({'metadata': metadata, 'deleted': deleted}).encode('utf-8')).hexdigest()


# pgvectorのパラメーター表現を生成する関数
def vector_text(values):
    return json.dumps(validated_vector(values), allow_nan=False, separators=(',', ':'))


# 既存APIと同じ予約フィールドの検証を行う関数
def memory_metadata(memory_id, user_id, memory_type, text, metadata=None):
    if any(not isinstance(v, str) or not v.strip() for v in (memory_id, user_id, memory_type, text)):
        raise ValueError('記憶の識別子・本人・種類・本文が必要です。')
    result = {'text': text, 'user_id': user_id, 'memory_type': memory_type}
    for key, value in (metadata or {}).items():
        if key in (*result, '_id'):
            raise ValueError('予約済みのメタデータ項目は上書きできません。')
        result[key] = value
    canonical(result)
    return result


class PgVectorMemoryStore:
    # 接続とEmbeddingを注入可能にし、本番はサーバー側設定だけを使う関数
    def __init__(self, database=None, embedder=None):
        self.database = database or PostgresDatabase()
        self.embedder = embedder

    # 承認済み・照合済みの世代だけを実アプリで使う関数
    def ready_profile(self, conn):
        with diagnostic_step('pgvector.profile_query'):
            row = conn.execute('''SELECT b.active_profile_id,p.configuration,p.dimensions,i.status,i.verified_report
                FROM rag.pgvector_backend b JOIN rag.embedding_profiles p ON p.profile_id=b.active_profile_id
                JOIN rag.pinecone_imports i ON i.batch_id=b.active_batch WHERE b.singleton''').fetchone()
        if row and self.embedder is None:
            with diagnostic_step('pgvector.embedder_initialization'):
                self.embedder = create_embedder(row[1])
        if (not row or row[3] != 'active' or not row[4] or not row[4].get('all_match')
                or row[2] != 1024 or str(row[0]) != self.embedder.profile_id
                or row[1] != self.embedder.configuration):
            with diagnostic_step('pgvector.profile_validation'):
                raise RuntimeError('pgvectorの移行・照合・モデル世代の有効化が未完了です。')
        return str(row[0])

    # 本人の現在版だけを固定所有者条件で取得する関数
    def head(self, conn, user_id, memory_id, lock=False):
        return conn.execute('''SELECT h.current_version_id,v.content_hash,v.metadata,v.tombstoned,v.profile_id
            FROM rag.pgvector_memories m JOIN rag.pgvector_heads h USING(user_id,memory_key)
            JOIN rag.pgvector_versions v ON v.user_id=h.user_id AND v.memory_key=h.memory_key
             AND v.version_id=h.current_version_id WHERE m.user_id=%s AND m.memory_id=%s'''
            + (' FOR UPDATE OF h' if lock else ''), (user_id, memory_id)).fetchone()

    # Embeddingの計算前後で版を照合し、遅延した更新の上書きを拒否する関数
    @timed('pgvector.register')
    # 処理内容を変更せず所要時間を計測する関数
    def save(self, memory_id, user_id, memory_type, text, metadata=None, expected_version=None):
        from evaluation_context import assert_learning_allowed
        assert_learning_allowed()
        fields = memory_metadata(memory_id, user_id, memory_type, text, metadata)
        fingerprint = content_hash(fields)
        with self.database.connection() as conn:
            profile = self.ready_profile(conn)
            if not conn.execute('SELECT 1 FROM app.participants WHERE user_id=%s', (user_id,)).fetchone():
                raise ValueError('登録済み本人の検索記憶だけを保存できます。')
            previous = self.head(conn, user_id, memory_id)
            if previous and previous[1] == fingerprint and not previous[3]:
                return str(previous[0])
            previous_id = str(previous[0]) if previous else None
            if expected_version is not None and previous_id != str(expected_version):
                raise ValueError('検索記憶の現在版が変更されています。')
            # 別プロファイルや別ユーザーのベクトルは再利用しない。
            reused = conn.execute('''SELECT embedding::text FROM rag.pgvector_versions
                WHERE user_id=%s AND profile_id=%s AND text_content=%s AND NOT tombstoned
                ORDER BY created_at DESC LIMIT 1''', (user_id, profile, text)).fetchone()
        if reused:
            values = validated_vector(json.loads(reused[0]), 1024, True)
            if hasattr(self.embedder, 'note_database_reuse'):
                self.embedder.note_database_reuse()
        else:
            values = validated_vector(encode_for_user(self.embedder, text, 'document', user_id), 1024, True)
        with Span('pgvector.persist'), self.database.transaction() as conn:
            self.ready_profile(conn)
            current = self.head(conn, user_id, memory_id, True)
            current_id = str(current[0]) if current else None
            if current and current[1] == fingerprint and not current[3]:
                return current_id
            if current_id != previous_id:
                raise ValueError('別の検索記憶更新が保存されています。再読込してください。')
            key = memory_key(user_id, memory_id)
            conn.execute('INSERT INTO rag.pgvector_memories(memory_key,user_id,memory_id) VALUES(%s,%s,%s) '
                         'ON CONFLICT(user_id,memory_id) DO NOTHING', (key, user_id, memory_id))
            version = str(uuid.uuid5(uuid.NAMESPACE_URL, canonical([key, current_id, profile, fingerprint])))
            conn.execute('''INSERT INTO rag.pgvector_versions(version_id,memory_key,user_id,profile_id,parent_version_id,
                memory_type,text_content,metadata,embedding,content_hash) VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::extensions.vector,%s)''',
                (version, key, user_id, profile, current_id, memory_type, text, canonical(fields), vector_text(values), fingerprint))
            self.set_head(conn, user_id, key, version)
            return version

    # 旧記録を削除せず、同一所有者の現在版ポインターだけを更新する関数
    def set_head(self, conn, user_id, key, version):
        conn.execute('''INSERT INTO rag.pgvector_heads(user_id,memory_key,current_version_id) VALUES(%s,%s,%s)
            ON CONFLICT(user_id,memory_key) DO UPDATE SET current_version_id=EXCLUDED.current_version_id,
            lock_version=rag.pgvector_heads.lock_version+1''', (user_id, key, version))

    # 本人の現在記憶を版識別子とともに読み出す関数
    @timed('pgvector.fetch')
    # 処理内容を変更せず所要時間を計測する関数
    def fetch(self, user_id, memory_id):
        if not user_id or not memory_id:
            raise ValueError('ユーザーIDと記憶IDが必要です。')
        with self.database.connection() as conn:
            self.ready_profile(conn)
            row = self.head(conn, user_id, memory_id)
            if not row or row[3]:
                return None
            return {'id': memory_id, 'version_id': str(row[0]), 'fields': row[2]}

    # 明示指定された本人の記憶を履歴の残るtombstone版で非表示にする関数
    @timed('pgvector.tombstone')
    # 処理内容を変更せず所要時間を計測する関数
    def delete(self, user_id, memory_id, expected_version=None):
        from evaluation_context import assert_learning_allowed
        assert_learning_allowed()
        if not user_id or not memory_id:
            raise ValueError('ユーザーIDと記憶IDが必要です。')
        with self.database.transaction() as conn:
            profile = self.ready_profile(conn)
            row = self.head(conn, user_id, memory_id, True)
            if not row or row[3]:
                return False
            if expected_version is not None and str(row[0]) != str(expected_version):
                raise ValueError('検索記憶の現在版が変更されています。')
            key, fingerprint = memory_key(user_id, memory_id), content_hash(row[2], True)
            version = str(uuid.uuid5(uuid.NAMESPACE_URL, canonical([key, str(row[0]), profile, fingerprint])))
            conn.execute('''INSERT INTO rag.pgvector_versions(version_id,memory_key,user_id,profile_id,parent_version_id,
                memory_type,text_content,metadata,embedding,content_hash,tombstoned)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,NULL,%s,true)''',
                (version, key, user_id, profile, row[0], row[2]['memory_type'], row[2]['text'], canonical(row[2]), fingerprint))
            self.set_head(conn, user_id, key, version)
            return True

    # 所有者・現在版・確認状態・メタデータで絞り、正確なcosine類似順を返す関数
    @timed('pgvector.search')
    # 処理内容を変更せず所要時間を計測する関数
    def search(self, user_id, query_text, memory_type=None, top_k=5, metadata_filter=None, fields=None):
        if not isinstance(user_id, str) or not user_id.strip() or not isinstance(query_text, str):
            raise ValueError('検索する本人と文章が必要です。')
        if type(top_k) is not int or not 0 <= top_k <= 1000:
            raise ValueError('top_kが範囲外です。')
        if fields is not None and (not isinstance(fields, list) or any(not isinstance(f, str) for f in fields)):
            raise ValueError('取得フィールドが不正です。')
        condition = metadata_filter or {}
        if memory_type is not None:
            condition = {'$and': [{'memory_type': {'$eq': memory_type}}, condition]}
        with diagnostic_step('pgvector.search_filter'):
            expression, params = compile_filter(condition)
        if not top_k or not query_text.strip():
            return {'result': {'hits': []}}
        with diagnostic_step('pgvector.search_initialization'):
            with self.database.connection() as conn:
                self.ready_profile(conn)
        with diagnostic_step('pgvector.query_embedding'):
            query_vector = validated_vector(encode_for_user(self.embedder, query_text, 'query', user_id), 1024, True)
        with Span('pgvector.similarity_sql'), self.database.connection() as conn:
            profile = self.ready_profile(conn)
            # exact searchを採用し、ANN後のフィルターによる件数不足を避ける。
            rows = conn.execute('''SELECT v.memory_id,v.metadata,
                1-(v.embedding OPERATOR(extensions.<=>) %s::extensions.vector) AS score
                FROM rag.pgvector_searchable v WHERE v.user_id=%s AND v.profile_id=%s AND ''' + expression
                + ' ORDER BY v.embedding OPERATOR(extensions.<=>) %s::extensions.vector,v.memory_id LIMIT %s',
                (vector_text(query_vector), user_id, profile, *params, vector_text(query_vector), top_k)).fetchall()
        hits = []
        for memory_id, metadata, score in rows:
            selected = metadata if fields is None else {k: metadata[k] for k in fields if k in metadata}
            hits.append({'id': memory_id, '_id': memory_id, 'score': float(score), '_score': float(score), 'fields': selected})
        return {'result': {'hits': hits}}
