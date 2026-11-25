"""Pinecone全件の読取バックアップ・追加DDL・pgvector投入・完全照合。書込は明示承認のみ。"""
import argparse
import hashlib
import json
import sys
import uuid
from collections import Counter
from pathlib import Path

from .sheets_backup import protected_directory, json_bytes, digest
from vector_embeddings import (canonical, validated_vector, vector_hash, vector_bytes, profile_id,
                               GeminiEmbedder, create_embedder, encode_for_user, setting)
from pgvector_memory import memory_key, content_hash, vector_text, PgVectorMemoryStore
from postgres_storage import PostgresDatabase

INDEX_NAME = 'news-revision-memory'
TABLES = ('pinecone_imports', 'pinecone_archive', 'pgvector_memories', 'pgvector_versions', 'pgvector_heads', 'pgvector_backend')
DDL = Path(__file__).with_name('002_pgvector.sql')


# 共有poolerでも別プロジェクトのDBユーザーへ接続先が変わったことを検出する関数
def connection_fingerprint():
    from .postgres import connection_settings
    values = connection_settings()
    route = {key: str(values.get(key, '')) for key in ('host', 'port', 'dbname', 'user', 'sslmode')}
    return digest(canonical(route).encode('utf-8'))


# 実データを変更せず既存rag列・拡張とPinecone namespace設定だけを取得する関数
def inspect_readonly(output):
    report = {'supabase_writes': 0, 'pinecone_writes': 0}
    try:
        with PostgresDatabase().connection() as conn:
            with conn.transaction():
                conn.execute('SET TRANSACTION READ ONLY')
                report['rag_columns'] = conn.execute("SELECT table_name,column_name,data_type FROM information_schema.columns WHERE table_schema='rag' ORDER BY table_name,ordinal_position").fetchall()
                report['vector_extension'] = conn.execute("SELECT e.extversion,n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector'").fetchall()
                report['supabase_read_verified'] = True
    except Exception as exc:
        report['supabase_read_verified'] = False
        report['supabase_error_type'] = type(exc).__name__
    try:
        from pinecone_client import get_pinecone_index, inspect_index_configuration
        report['pinecone_description'] = inspect_index_configuration()
        report['pinecone_stats'] = as_dict(get_pinecone_index().describe_index_stats())
        report['pinecone_read_verified'] = True
    except Exception as exc:
        report['pinecone_read_verified'] = False
        report['pinecone_error_type'] = type(exc).__name__
    protected_directory(Path(output).parent)
    with Path(output).open('xb') as stream:
        stream.write(json_bytes(report))
    return {k: v for k, v in report.items() if k in ('supabase_writes', 'pinecone_writes', 'supabase_read_verified', 'pinecone_read_verified')}


# SDKのバージョン差を吸収して辞書にする関数
def as_dict(value):
    if isinstance(value, dict):
        return value
    return value.to_dict() if hasattr(value, 'to_dict') else value.model_dump()


# namespace・ID・元ベクトル・メタデータの完全な照合ハッシュを作る関数
def record_hash(record):
    return digest(canonical(record).encode('utf-8'))


# listのページ応答をIDの配列へ変換する関数
def page_ids(page):
    items = page if isinstance(page, (list, tuple)) else as_dict(page).get('vectors', [])
    return [i if isinstance(i, str) else i.get('id') if isinstance(i, dict) else i.id for i in items]


# リクエストID等の可変通信情報を除き件数と次元だけを比較する関数
def index_statistics(index):
    value = as_dict(index.describe_index_stats())
    namespaces = value.get('namespaces')
    if not isinstance(namespaces, dict):
        raise ValueError('全namespaceを確認できません。')
    return {'dimension': value.get('dimension'), 'total_vector_count': value.get('total_vector_count'),
            'namespaces': {key: {'vector_count': as_dict(item).get('vector_count')} for key, item in namespaces.items()}}


# 全namespaceを列挙しdense値と全メタデータを変更せず読み取る関数
def read_snapshot(index):
    before = index_statistics(index)
    namespaces = before.get('namespaces')
    if not isinstance(namespaces, dict) or not isinstance(before.get('dimension'), int):
        raise ValueError('インデックスの全namespaceと次元を取得できません。')
    result, counts = [], {}
    for namespace in sorted(namespaces):
        expected = as_dict(namespaces[namespace]).get('vector_count')
        seen = set()
        for page in index.list(namespace=namespace, limit=100, timeout=30):
            ids = page_ids(page)
            if any(not isinstance(i, str) or not i or i in seen for i in ids) or len(ids) != len(set(ids)):
                raise ValueError('listのIDに欠損・重複があります。')
            fetched = as_dict(index.fetch(ids=ids, namespace=namespace, timeout=30))
            if fetched.get('namespace', namespace) != namespace or set(fetched.get('vectors', {})) != set(ids):
                raise ValueError('list/fetchのnamespace・ID集合が一致しません。')
            for mid in ids:
                item = as_dict(fetched['vectors'][mid])
                if item.get('id', mid) != mid or not isinstance(item.get('metadata', {}), dict):
                    raise ValueError('fetch原本のID・メタデータが不正です。')
                values = validated_vector(item.get('values'), before['dimension'])
                result.append({'namespace': namespace, 'id': mid, 'values': values,
                               'metadata': item.get('metadata', {}), 'sparse_values': item.get('sparse_values')})
                seen.add(mid)
        if len(seen) != expected:
            raise ValueError('namespaceの全件数と取得件数が一致しません。')
        counts[namespace] = len(seen)
    after = index_statistics(index)
    if before != after or sum(counts.values()) != before.get('total_vector_count'):
        raise ValueError('取得中にインデックス件数または設定が変化しました。')
    return sorted(result, key=lambda r: (r['namespace'], r['id'])), before


# 原文を出力せず件数・型・次元の内訳を計数する関数
def inventory(records):
    return {'total': len(records), 'namespace_count': len({r['namespace'] for r in records}),
            'users': dict(Counter(str(r['metadata'].get('user_id')) for r in records)),
            'memory_types': dict(Counter(str(r['metadata'].get('memory_type')) for r in records)),
            'dimensions': dict(Counter(str(len(r['values'])) for r in records))}


# 全レコードを2回取得して観測上の一致を検証しGit除外領域へ新規保存する関数
def export(index, directory, description=None):
    directory = protected_directory(directory)
    directory.mkdir(parents=True, exist_ok=False)
    first, stats = read_snapshot(index)
    raw = ''.join(canonical(r) + '\n' for r in first).encode('utf-8')
    (directory / 'vectors.jsonl').write_bytes(raw)
    second, second_stats = read_snapshot(index)
    stable = canonical(first) == canonical(second) and stats == second_stats
    manifest = {'format_version': 1, 'batch_id': str(uuid.uuid4()), 'source_index': INDEX_NAME,
                'description': description or {}, 'stats': stats, 'inventory': inventory(first),
                'records_hash': digest(raw), 'stable_two_reads': stable, 'source_writes': 0,
                'shared_namespace_present': 'user-memories' in stats['namespaces'],
                'note': '最終移行時には全writerを停止する。2回一致は稼働中サービスのトランザクション保証ではない。'}
    (directory / 'manifest.json').write_bytes(json_bytes(manifest))
    if not stable:
        raise ValueError('読取中に内容が変化しました。原バックアップを保持し新規取得してください。')
    return manifest


# バックアップのバイト・各ID・次元・件数を検証する関数
def load_export(directory):
    directory = Path(directory)
    manifest = json.loads((directory / 'manifest.json').read_bytes())
    raw = (directory / 'vectors.jsonl').read_bytes()
    source_valid = (manifest.get('source_index') == INDEX_NAME or
                    (manifest.get('source_kind') == 'pgvector' and manifest.get('source_index') == 'pgvector'))
    if (manifest.get('format_version') != 1 or not source_valid
            or not manifest.get('stable_two_reads') or digest(raw) != manifest['records_hash']):
        raise ValueError('未照合または変更されたPineconeバックアップです。')
    records = [json.loads(line) for line in raw.splitlines() if line]
    if inventory(records) != manifest['inventory']:
        raise ValueError('バックアップの件数・ユーザー・種類・次元が一致しません。')
    if len({(r['namespace'], r['id']) for r in records}) != len(records):
        raise ValueError('バックアップに重複したsource IDがあります。')
    for record in records:
        validated_vector(record['values'], manifest['stats']['dimension'])
    return manifest, records


# 原ベクトルを保持したまま別の固定Embedding空間の検索投影をローカルに準備する関数
def prepare(source, directory, embedder=None, cache_path=None):
    manifest, records = load_export(source)
    embedder = embedder or GeminiEmbedder(cache_path=cache_path)
    directory = protected_directory(directory)
    directory.mkdir(parents=True, exist_ok=False)
    identities = Counter((r['metadata'].get('user_id'), r['id']) for r in records)
    active, issues = [], []
    for record in records:
        metadata = record['metadata']
        if (any(not isinstance(metadata.get(k), str) or not metadata[k].strip() for k in ('user_id', 'memory_type', 'text'))
                or identities[(metadata.get('user_id'), record['id'])] > 1):
            issues.append({'namespace': record['namespace'], 'id': record['id'], 'reason': 'missing_identity_text_or_duplicate_logical_id'})
            continue
        if record.get('embedding_profile_id') == embedder.profile_id:
            values = validated_vector(record['values'], 1024, True)
            if hasattr(embedder, 'note_database_reuse'):
                embedder.note_database_reuse()
        else:
            values = validated_vector(encode_for_user(embedder, metadata['text'], 'document', metadata['user_id']), 1024, True)
        active.append({'namespace': record['namespace'], 'id': record['id'], 'metadata': metadata,
                       'values': values, 'source_record_hash': record_hash(record)})
    active_bytes = ''.join(canonical(r) + '\n' for r in active).encode('utf-8')
    (directory / 'active.jsonl').write_bytes(active_bytes)
    new_generation = isinstance(embedder, GeminiEmbedder)
    batch = (str(uuid.uuid5(uuid.NAMESPACE_URL, canonical(['embedding-generation', manifest['batch_id'], embedder.profile_id])))
             if new_generation else manifest['batch_id'])
    result = {'format_version': 1, 'source': str(Path(source).resolve()), 'batch_id': batch,
              'source_manifest_hash': digest((Path(source) / 'manifest.json').read_bytes()),
              'active_hash': digest(active_bytes), 'profile': embedder.configuration, 'profile_id': embedder.profile_id,
              'archive_count': len(records), 'active_count': len(active), 'issues': issues,
              'activation_ready': not issues and len(records) == len(active), 'approval_required': True}
    if new_generation:
        result.update(strategy='new_profile', source_batch_id=manifest['batch_id'])
    if hasattr(embedder, 'stats'):
        result['embedding_metrics'] = embedder.stats()
    (directory / 'prepared.json').write_bytes(json_bytes(result))
    return result


# 準備済み投影と元バックアップの対応を検証する関数
def load_prepared(directory):
    directory = Path(directory)
    prepared = json.loads((directory / 'prepared.json').read_bytes())
    if prepared.get('profile', {}).get('dimensions') != 1024:
        raise ValueError('検索用Embedding世代の次元が一致しません。')
    manifest, original = load_export(prepared['source'])
    raw = (directory / 'active.jsonl').read_bytes()
    expected_batch = (str(uuid.uuid5(uuid.NAMESPACE_URL, canonical(['embedding-generation', manifest['batch_id'], prepared['profile_id']])))
                      if prepared.get('strategy') == 'new_profile' else manifest['batch_id'])
    if (digest(raw) != prepared['active_hash'] or prepared['batch_id'] != expected_batch
            or prepared['profile_id'] != profile_id(prepared['profile'])
            or digest((Path(prepared['source']) / 'manifest.json').read_bytes()) != prepared['source_manifest_hash']):
        raise ValueError('投影とバックアップのハッシュが一致しません。')
    active = [json.loads(line) for line in raw.splitlines() if line]
    by_id = {(r['namespace'], r['id']): r for r in original}
    if len(active) != prepared['active_count'] or len({(r['namespace'], r['id']) for r in active}) != len(active):
        raise ValueError('検索投影の件数が不正です。')
    for row in active:
        source = by_id.get((row['namespace'], row['id']))
        if source is None or row['metadata'] != source['metadata'] or row['source_record_hash'] != record_hash(source):
            raise ValueError('検索投影が原本のメタデータと一致しません。')
        validated_vector(row['values'], 1024, True)
    return prepared, manifest, original, active


# 現在のpgvector全件を同一READ ONLY snapshotで退避しE5原本を更新しない関数
def export_pgvector(database, directory):
    directory = protected_directory(directory)
    directory.mkdir(parents=True, exist_ok=False)
    with database.connection() as conn:
        with conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            rows = conn.execute('''SELECT m.memory_id,v.user_id,v.metadata,v.embedding::text,v.profile_id,v.version_id
                FROM rag.pgvector_memories m JOIN rag.pgvector_heads h USING(user_id,memory_key)
                JOIN rag.pgvector_versions v ON v.user_id=h.user_id AND v.memory_key=h.memory_key AND v.version_id=h.current_version_id
                WHERE NOT v.tombstoned ORDER BY v.user_id,m.memory_id''').fetchall()
    records = [{'namespace': 'pgvector:' + str(row[4]), 'id': row[0],
                'values': validated_vector(json.loads(row[3]), 1024, True), 'metadata': row[2], 'sparse_values': None,
                'embedding_profile_id': str(row[4]), 'expected_head': str(row[5])} for row in rows]
    raw = ''.join(canonical(r) + '\n' for r in records).encode('utf-8')
    (directory / 'vectors.jsonl').write_bytes(raw)
    manifest = {'format_version': 1, 'batch_id': str(uuid.uuid4()), 'source_index': 'pgvector', 'source_kind': 'pgvector',
                'inventory': inventory(records), 'stats': {'dimension': 1024, 'total_vector_count': len(records)},
                'records_hash': digest(raw), 'stable_two_reads': True, 'consistency': 'repeatable_read_snapshot', 'source_writes': 0}
    (directory / 'manifest.json').write_bytes(json_bytes(manifest))
    return manifest


# 同じ原snapshotでもモデル別の移行manifestを作り旧E5 batchを上書きしない関数
def import_manifest(prepared, manifest):
    if prepared.get('strategy') != 'new_profile':
        return manifest, prepared['source_manifest_hash']
    value = dict(manifest, embedding_generation=prepared['profile_id'], source_manifest_hash=prepared['source_manifest_hash'])
    return value, digest(canonical(value).encode('utf-8'))


# 接続先とrag既存定義・拡張の有無をREAD ONLYで調査する関数
def preflight(database, directory, output):
    from .postgres import connection_settings, public_settings
    prepared, manifest, original, _ = load_prepared(directory)
    with database.connection() as conn:
        with conn.transaction():
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            extension = conn.execute("SELECT e.extversion,n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector'").fetchone()
            columns = conn.execute("SELECT table_name,column_name,data_type FROM information_schema.columns WHERE table_schema='rag' ORDER BY table_name,ordinal_position").fetchall()
            dbname, oid = conn.execute('SELECT current_database(),(SELECT oid::text FROM pg_database WHERE datname=current_database())').fetchone()
            participants = {r[0] for r in conn.execute('SELECT user_id FROM app.participants').fetchall()}
    missing_users = sorted({r['metadata']['user_id'] for r in original if isinstance(r['metadata'].get('user_id'), str)} - participants)
    result = {'target': public_settings(connection_settings())['target'], 'database': dbname, 'database_oid': oid,
              'connection_fingerprint': connection_fingerprint(),
              'batch_id': manifest['batch_id'], 'prepared_hash': digest((Path(directory) / 'prepared.json').read_bytes()),
              'ddl_hash': digest(DDL.read_bytes()), 'extension': extension, 'rag_columns': columns,
              'new_tables_present': sorted({r[0] for r in columns} & set(TABLES)),
              'missing_user_count': len(missing_users), 'activation_ready': prepared['activation_ready'],
              'unknown_owners_policy': 'preserve_original_id_and_vectors_but_exclude_from_search',
              'source_manifest_hash': prepared['source_manifest_hash'], 'supabase_writes': 0, 'pinecone_writes': 0}
    protected_directory(Path(output).parent)
    with Path(output).open('xb') as stream:
        stream.write(json_bytes(result))
    return result


# 接続先・DB識別子・DDL・準備データの承認内容を照合する関数
def approved_target(database, directory, plan, target):
    from .postgres import connection_settings, public_settings
    load_prepared(directory)
    report = json.loads(Path(plan).read_bytes())
    with database.connection() as conn:
        dbname, oid = conn.execute('SELECT current_database(),(SELECT oid::text FROM pg_database WHERE datname=current_database())').fetchone()
    if (not target or target != report['target'] or target != public_settings(connection_settings())['target']
            or report.get('connection_fingerprint') != connection_fingerprint()
            or dbname != report['database'] or oid != report['database_oid']
            or report['ddl_hash'] != digest(DDL.read_bytes())
            or report['prepared_hash'] != digest((Path(directory) / 'prepared.json').read_bytes())):
        raise ValueError('確認済み接続先または移行内容が変化しています。')
    return report


# 既存表と衝突しない場合だけ承認済み追加DDLを原子的に適用する関数
def apply_schema(database):
    from .postgres import transaction_body
    with database.transaction() as conn:
        existing = conn.execute("SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='rag' AND c.relname=ANY(%s)", (list(TABLES),)).fetchall()
        if existing:
            raise ValueError('pgvector追加表が既に存在します。上書きしません。')
        conn.execute(transaction_body(DDL.read_bytes().decode('utf-8')), prepare=False)


# モデル世代と原ベクトル・全メタデータ・検索投影を上書きなしで一括投入する関数
def import_prepared(database, directory):
    prepared, manifest, records, active = load_prepared(directory)
    batch, profile = prepared['batch_id'], prepared['profile_id']
    ledger, ledger_hash = import_manifest(prepared, manifest)
    with database.transaction() as conn:
        existing = conn.execute('SELECT manifest_hash FROM rag.pinecone_imports WHERE batch_id=%s', (batch,)).fetchone()
        if existing:
            if existing[0] != ledger_hash:
                raise ValueError('同じbatch IDで異なる原本は保存できません。')
            result = verify(database, directory)
            if not result['all_match']:
                raise ValueError('保存済み移行データと原本が一致しません。')
            return result
        configuration = prepared['profile']
        old_profile = conn.execute('SELECT configuration FROM rag.embedding_profiles WHERE profile_id=%s', (profile,)).fetchone()
        if old_profile and old_profile[0] != configuration:
            raise ValueError('同じモデル世代IDで異なる設定は使用できません。')
        if not old_profile:
            conn.execute('''INSERT INTO rag.embedding_profiles(profile_id,provider,model,model_revision,dimensions,configuration,configuration_hash)
                VALUES(%s,%s,%s,%s,1024,%s::jsonb,%s)''', (profile, configuration['provider'], configuration['model'],
                configuration['revision'], canonical(configuration), digest(canonical(configuration).encode())))
        conn.execute('''INSERT INTO rag.pinecone_imports(batch_id,manifest_hash,source_index,source_count,manifest,status)
            VALUES(%s,%s,%s,%s,%s::jsonb,'archived')''', (batch, ledger_hash, manifest['source_index'], len(records), canonical(ledger)))
        for row in records:
            metadata = row['metadata']
            conn.execute('''INSERT INTO rag.pinecone_archive(batch_id,namespace,record_id,user_id,memory_type,dimension,
                metadata,source_vector,sparse_values,record_hash,vector_hash,vector_bytes)
                VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::extensions.vector,%s::jsonb,%s,%s,%s)''',
                (batch, row['namespace'], row['id'], metadata.get('user_id') if isinstance(metadata.get('user_id'), str) else None,
                 metadata.get('memory_type') if isinstance(metadata.get('memory_type'), str) else None, len(row['values']),
                 canonical(metadata), vector_text(row['values']), canonical(row['sparse_values']), record_hash(row), vector_hash(row['values']), vector_bytes(row['values'])))
        source_by_id = {(r['namespace'], r['id']): r for r in records}
        for row in active:
            metadata = row['metadata']
            uid, mid = metadata['user_id'], row['id']
            key = memory_key(uid, mid)
            version = str(uuid.uuid5(uuid.NAMESPACE_URL, canonical([batch, row['namespace'], mid, profile])))
            parent = None
            if prepared.get('strategy') == 'new_profile':
                head = conn.execute('''SELECT h.current_version_id,v.metadata FROM rag.pgvector_memories m
                    JOIN rag.pgvector_heads h USING(user_id,memory_key) JOIN rag.pgvector_versions v ON v.version_id=h.current_version_id
                    WHERE m.user_id=%s AND m.memory_id=%s FOR UPDATE OF h''', (uid, mid)).fetchone()
                source = source_by_id[(row['namespace'], mid)]
                if head and (head[1] != metadata or (source.get('expected_head') and str(head[0]) != source['expected_head'])):
                    raise ValueError('現在の記憶が元snapshotから変更されています。')
                if not head and source.get('expected_head'):
                    raise ValueError('snapshotの現在版が見つかりません。')
                parent = head[0] if head else None
                conn.execute('INSERT INTO rag.pgvector_memories(memory_key,user_id,memory_id) VALUES(%s,%s,%s) ON CONFLICT(user_id,memory_id) DO NOTHING', (key, uid, mid))
            else:
                # 旧初回移行の互換経路は既存IDに衝突したら停止する。
                conn.execute('INSERT INTO rag.pgvector_memories(memory_key,user_id,memory_id) VALUES(%s,%s,%s)', (key, uid, mid))
            conn.execute('''INSERT INTO rag.pgvector_versions(version_id,memory_key,user_id,profile_id,memory_type,text_content,
                metadata,embedding,content_hash,source_batch,source_namespace,source_record_id,source_record_hash,parent_version_id)
                VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::extensions.vector,%s,%s,%s,%s,%s,%s)''',
                (version, key, uid, profile, metadata['memory_type'], metadata['text'], canonical(metadata), vector_text(row['values']),
                 content_hash(metadata), batch, row['namespace'], mid, row['source_record_hash'], parent))
            if prepared.get('strategy') != 'new_profile':
                conn.execute('INSERT INTO rag.pgvector_heads(user_id,memory_key,current_version_id) VALUES(%s,%s,%s)', (uid, key, version))
        result = verify(database, directory)
        if not result['all_match']:
            raise ValueError('COMMIT前の移行照合が不一致です。')
    return result


# 元の全ID・ユーザー・種別・次元・float32ベクトル・メタデータを読み取り専用照合する関数
def verify(database, directory):
    prepared, manifest, original, active = load_prepared(directory)
    with database.connection() as conn:
        # import中は呼出元の書込トランザクション内でSELECTだけを実行する。
        rows = conn.execute('''SELECT namespace,record_id,user_id,memory_type,dimension,metadata,source_vector::text,
            sparse_values,record_hash,vector_hash,vector_bytes FROM rag.pinecone_archive WHERE batch_id=%s''', (prepared['batch_id'],)).fetchall()
        actual = {(r[0], r[1]): r for r in rows}
        archive_match = len(actual) == len(rows) == len(original)
        for row in original:
            saved = actual.get((row['namespace'], row['id']))
            metadata = row['metadata']
            if not saved:
                archive_match = False
                continue
            archive_match &= (saved[2] == (metadata.get('user_id') if isinstance(metadata.get('user_id'), str) else None)
                and saved[3] == (metadata.get('memory_type') if isinstance(metadata.get('memory_type'), str) else None)
                and saved[4] == len(row['values']) and saved[5] == metadata and saved[7] == row['sparse_values']
                and saved[8] == record_hash(row) and saved[9] == vector_hash(row['values'])
                and validated_vector(json.loads(saved[6])) == validated_vector(row['values'])
                and bytes(saved[10]) == vector_bytes(row['values']))
        projected = conn.execute('''SELECT v.source_namespace,v.source_record_id,m.memory_id,v.user_id,v.memory_type,
            v.metadata,v.embedding::text,v.source_record_hash,v.profile_id,v.text_content,v.content_hash
            FROM rag.pgvector_versions v JOIN rag.pgvector_memories m USING(user_id,memory_key)
            WHERE v.source_batch=%s''', (prepared['batch_id'],)).fetchall()
        by_id = {(r[0], r[1]): r for r in projected}
        active_match = len(projected) == len(by_id) == len(active)
        for row in active:
            saved = by_id.get((row['namespace'], row['id']))
            m = row['metadata']
            active_match &= bool(saved and saved[2] == row['id'] and saved[3] == m['user_id'] and saved[4] == m['memory_type']
                and saved[5] == m and vector_hash(json.loads(saved[6])) == vector_hash(row['values'])
                and saved[7] == row['source_record_hash'] and str(saved[8]) == prepared['profile_id']
                and saved[9] == m['text'] and saved[10] == content_hash(m))
        current_initial = conn.execute('''SELECT count(*) FROM rag.pgvector_heads h JOIN rag.pgvector_versions v
            ON v.user_id=h.user_id AND v.memory_key=h.memory_key AND v.version_id=h.current_version_id
            WHERE v.source_batch=%s''', (prepared['batch_id'],)).fetchone()[0]
        base_heads_match = True
        coverage = True
        if prepared.get('strategy') == 'new_profile':
            staged = conn.execute('''SELECT v.user_id,m.memory_id,v.parent_version_id,h.current_version_id,v.version_id
                FROM rag.pgvector_versions v JOIN rag.pgvector_memories m USING(user_id,memory_key)
                LEFT JOIN rag.pgvector_heads h USING(user_id,memory_key) WHERE v.source_batch=%s''', (prepared['batch_id'],)).fetchall()
            base_heads_match = all(r[2] == r[3] or r[4] == r[3] for r in staged)
            current = conn.execute('''SELECT v.user_id,m.memory_id FROM rag.pgvector_heads h
                JOIN rag.pgvector_memories m USING(user_id,memory_key)
                JOIN rag.pgvector_versions v ON v.version_id=h.current_version_id WHERE NOT v.tombstoned''').fetchall()
            coverage = set(current).issubset({(r[0], r[1]) for r in staged})
        heads_ready = base_heads_match and coverage if prepared.get('strategy') == 'new_profile' else current_initial == len(active)
    return {'batch_id': prepared['batch_id'], 'archive_count': len(rows), 'expected_archive_count': len(original),
            'active_count': len(projected), 'expected_active_count': len(active), 'archive_match': bool(archive_match),
            'active_match': bool(active_match), 'all_match': bool(archive_match and active_match),
            'activation_ready': bool(prepared['activation_ready'] and archive_match and active_match and heads_ready),
            'base_heads_match': base_heads_match, 'coverage': coverage,
            'current_imported_heads': current_initial, 'writes': 0}


# 完全照合とsource凍結を確認した後だけ切替マーカーを有効化する関数
def activate(database, directory, index=None):
    if setting('RAG_WRITES_FROZEN', '0') != '1':
        raise ValueError('全writerの停止とRAG_WRITES_FROZEN=1を確認してください。')
    prepared, manifest, original, _ = load_prepared(directory)
    if manifest.get('source_kind') != 'pgvector':
        current, _ = read_snapshot(index)
        if canonical(current) != canonical(original):
            raise ValueError('Pineconeがバックアップ後に変化しています。最終snapshotを再取得してください。')
    with database.transaction() as conn:
        report = verify(database, directory)
        if not report['activation_ready']:
            raise ValueError('全件移行・照合・再Embeddingが未完了です。')
        if prepared.get('strategy') == 'new_profile':
            conn.execute('''INSERT INTO rag.pgvector_heads(user_id,memory_key,current_version_id)
                SELECT user_id,memory_key,version_id FROM rag.pgvector_versions WHERE source_batch=%s
                ON CONFLICT(user_id,memory_key) DO UPDATE SET current_version_id=EXCLUDED.current_version_id,
                lock_version=rag.pgvector_heads.lock_version+1''', (prepared['batch_id'],))
        conn.execute("UPDATE rag.pinecone_imports SET status='active',verified_report=%s::jsonb WHERE batch_id=%s",
                     (canonical(report), prepared['batch_id']))
        conn.execute('UPDATE rag.pgvector_backend SET active_batch=%s,active_profile_id=%s,activated_at=now() WHERE singleton',
                     (prepared['batch_id'], prepared['profile_id']))
    return report


# 原本や鍵を出力せず承認付きCLIを実行する関数
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('inspect', 'export', 'export-pg', 'prepare', 'preflight', 'apply-ddl', 'import', 'verify', 'activate'))
    parser.add_argument('--source', type=Path)
    parser.add_argument('--directory', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--confirm-target')
    parser.add_argument('--approve-write', action='store_true')
    parser.add_argument('--approve-embedding-api', action='store_true')
    parser.add_argument('--cache-path', type=Path)
    parser.add_argument('--confirm-writers-paused', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.command in ('apply-ddl', 'import', 'activate') and (not args.approve_write or not args.plan or not args.confirm_target):
            raise ValueError('本番書込には接続先と実行内容の明示承認が必要です。')
        if args.command == 'inspect':
            if not args.output:
                raise ValueError('--outputが必要です。')
            summary = inspect_readonly(args.output)
        elif args.command == 'export':
            from pinecone_client import get_pinecone_index, inspect_index_configuration
            if not args.output:
                raise ValueError('--outputが必要です。')
            result = export(get_pinecone_index(), args.output, inspect_index_configuration())
            summary = {'source_count': result['inventory']['total'], 'stable': result['stable_two_reads'], 'source_writes': 0}
        elif args.command == 'export-pg':
            if not args.output:
                raise ValueError('--outputが必要です。')
            result = export_pgvector(PostgresDatabase(), args.output)
            summary = {'source_count': result['inventory']['total'], 'writes': 0}
        elif args.command == 'prepare':
            if not args.source or not args.output:
                raise ValueError('--sourceと--outputが必要です。')
            if not args.approve_embedding_api:
                raise ValueError('Geminiへの原文送信には--approve-embedding-apiが必要です。')
            result = prepare(args.source, args.output, cache_path=args.cache_path)
            summary = {k: result[k] for k in ('archive_count', 'active_count', 'activation_ready')}
        else:
            if not args.directory:
                raise ValueError('--directoryが必要です。')
            database = PostgresDatabase()
            if args.command == 'preflight':
                if not args.output:
                    raise ValueError('--outputが必要です。')
                result = preflight(database, args.directory, args.output)
                summary = {k: result[k] for k in ('missing_user_count', 'activation_ready', 'supabase_writes', 'pinecone_writes')}
            elif args.command == 'verify':
                # 実機照合は明示的なREAD ONLYで囲む。
                with database.connection() as conn:
                    with conn.transaction():
                        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                        result = verify(database, args.directory)
                if not args.output:
                    raise ValueError('--outputが必要です。')
                protected_directory(args.output.parent)
                with args.output.open('xb') as stream:
                    stream.write(json_bytes(result))
                summary = result
            else:
                approved_target(database, args.directory, args.plan, args.confirm_target)
                if args.command == 'apply-ddl':
                    apply_schema(database)
                    summary = {'additional_schema_applied': True, 'pinecone_writes': 0}
                elif args.command == 'import':
                    summary = import_prepared(database, args.directory)
                else:
                    if not args.confirm_writers_paused:
                        raise ValueError('全writer停止の確認が必要です。')
                    from pinecone_client import get_pinecone_index
                    prepared_manifest = load_prepared(args.directory)[1]
                    summary = activate(database, args.directory, None if prepared_manifest.get('source_kind') == 'pgvector' else get_pinecone_index())
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({'failed': True, 'type': type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
