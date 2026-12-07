"""原本を保持する永続outboxと期限付きのユーザー別ワーカー権限。"""
import json
import uuid
from contextvars import ContextVar
from functools import wraps

from performance_metrics import timed
from postgres_storage import PostgresDatabase

worker_fence = ContextVar('correction_job_fence', default=None)
MAX_ATTEMPTS = 5
LEASE_SECONDS = 180


# 本番追加DDL適用前は従来経路を維持する明示フラグを確認する関数
def deferred_enabled():
    from vector_embeddings import setting
    return str(setting('CORRECTION_DEFERRED_SYNC_ENABLED', '0')).lower() in ('1', 'true', 'yes')


# 価値観v2とpgvectorの設定が揃わない遅延保存を安全に拒否する関数
def validate_deferred_configuration():
    from value_learning import schema_enabled
    from pinecone_client import rag_backend
    if not schema_enabled() or rag_backend() != 'pgvector':
        raise ValueError('後続処理の分離にはRAG v2とpgvectorの有効化が必要です。')


# ニュースと対話の必須データ全体を一度のCOMMITまでまとめる関数
def atomic_deferred_save(function):
    @wraps(function)
    # 遅延保存時だけ原本と評価とジョブを同じトランザクションにする関数
    def wrapped(*args, **kwargs):
        if not deferred_enabled():
            return function(*args, **kwargs)
        validate_deferred_configuration()
        from database import get_spreadsheet
        backend = get_spreadsheet()
        if not isinstance(backend, PostgresDatabase):
            raise ValueError('後続処理の永続化にはPostgreSQLが必要です。')
        with backend.transaction():
            return function(*args, **kwargs)
    return wrapped


class CorrectionJobs:
    # 接続境界を受け取り本番とローカル検証で同じSQLを使う関数
    def __init__(self, database=None):
        self.database = database or PostgresDatabase()

    # 個人の原文を複製せず固定キーの実行予定を原子的に追記する関数
    @timed('deferred.enqueue')
    # ジョブの二重追加を一意制約で防止する関数
    def enqueue(self, user_id, kind, request_key, correction_id=None, revision_id=None):
        from evaluation_context import assert_learning_allowed
        assert_learning_allowed()
        from access_control import require_owner
        require_owner(user_id, write=True)
        if kind not in ('rag_sync', 'common_extract') or not user_id or not request_key:
            raise ValueError('後続処理の識別情報が不正です。')
        job_id = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(['correction-job', user_id, kind, request_key]))
        with self.database.transaction() as conn:
            conn.execute('''INSERT INTO private.correction_jobs(job_id,user_id,kind,request_key,correction_id,revision_id)
                VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(user_id,kind,request_key) DO NOTHING''',
                (job_id, user_id, kind, request_key, correction_id, revision_id))
        return str(job_id)

    # 実行可能な最古のジョブをSKIP LOCKEDとユーザーleaseで一件だけ確保する関数
    @timed('deferred.claim')
    # クラッシュした処理を期限切れ後に回収する関数
    def claim(self):
        with self.database.connection() as conn, conn.transaction():
            conn.execute("SET LOCAL lock_timeout='5s'")
            conn.execute("SET LOCAL statement_timeout='10s'")
            conn.execute('''WITH expired AS (SELECT job_id FROM private.correction_jobs
                WHERE status='running' AND lease_until<=now() AND attempts>=%s FOR UPDATE SKIP LOCKED)
                UPDATE private.correction_jobs j SET status='dead',last_error_code='lease_expired'
                FROM expired e WHERE j.job_id=e.job_id''', (MAX_ATTEMPTS,))
            row = conn.execute('''SELECT j.job_id,j.user_id,j.kind FROM private.correction_jobs j
                WHERE ((j.status IN ('pending','retry') AND j.available_at<=now())
                    OR (j.status='running' AND j.lease_until<=now())) AND j.attempts<%s
                AND NOT EXISTS (SELECT 1 FROM private.correction_jobs older WHERE older.user_id=j.user_id
                    AND older.sequence_no<j.sequence_no AND older.status IN ('pending','running','retry'))
                AND NOT EXISTS (SELECT 1 FROM private.correction_job_leases l WHERE l.user_id=j.user_id AND l.lease_until>now())
                ORDER BY j.sequence_no FOR UPDATE OF j SKIP LOCKED LIMIT 1''', (MAX_ATTEMPTS,)).fetchone()
            if not row:
                return None
            token = uuid.uuid4()
            lease = conn.execute('''INSERT INTO private.correction_job_leases(user_id,lease_token,lease_until)
                VALUES(%s,%s,now()+%s*interval '1 second') ON CONFLICT(user_id) DO UPDATE
                SET lease_token=EXCLUDED.lease_token,lease_until=EXCLUDED.lease_until
                WHERE private.correction_job_leases.lease_until IS NULL OR private.correction_job_leases.lease_until<=now()
                RETURNING user_id''', (row[1], token, LEASE_SECONDS)).fetchone()
            if not lease:
                return None
            conn.execute('''UPDATE private.correction_jobs SET status='running',attempts=attempts+1,
                lease_token=%s,lease_until=now()+%s*interval '1 second',last_error_code=NULL WHERE job_id=%s''',
                (token, LEASE_SECONDS, row[0]))
            return {'job_id': str(row[0]), 'user_id': row[1], 'kind': row[2], 'token': str(token)}

    # 書込直前に所有権を確認して失効したワーカーの書込を拒否する関数
    def fence(self, conn, job):
        owned = conn.execute('''SELECT job_id FROM private.correction_jobs WHERE job_id=%s
            AND lease_token=%s AND status='running' FOR UPDATE''', (job['job_id'], job['token'])).fetchone()
        if not owned:
            raise RuntimeError('後続処理の実行権限が変更されています。')
        row = conn.execute('''UPDATE private.correction_job_leases SET lease_until=now()+%s*interval '1 second'
            WHERE user_id=%s AND lease_token=%s AND lease_until>now() RETURNING user_id''',
            (LEASE_SECONDS, job['user_id'], job['token'])).fetchone()
        if not row:
            raise RuntimeError('後続処理の実行権限が失効しました。')
        row = conn.execute('''UPDATE private.correction_jobs SET lease_until=now()+%s*interval '1 second'
            WHERE job_id=%s AND lease_token=%s AND status='running' RETURNING job_id''',
            (LEASE_SECONDS, job['job_id'], job['token'])).fetchone()
        if not row:
            raise RuntimeError('後続処理の実行権限が変更されています。')

    # 所有中のジョブだけを完了または上限付き再試行へ移す関数
    @timed('deferred.finish')
    # API例外の本文を保存せず失敗の状態だけを永続化する関数
    def finish(self, job, success):
        with self.database.connection() as conn, conn.transaction():
            current = conn.execute('''SELECT job_id FROM private.correction_jobs WHERE job_id=%s
                AND lease_token=%s AND status='running' FOR UPDATE''', (job['job_id'], job['token'])).fetchone()
            if not current:
                return False
            owned = conn.execute('''SELECT user_id FROM private.correction_job_leases WHERE user_id=%s
                AND lease_token=%s AND lease_until>now() FOR UPDATE''', (job['user_id'], job['token'])).fetchone()
            if not owned:
                return False
            row = conn.execute('''UPDATE private.correction_jobs SET
                status=CASE WHEN %s THEN 'succeeded' WHEN attempts>=%s THEN 'dead' ELSE 'retry' END,
                available_at=now()+LEAST(300,5*power(2,attempts)) * interval '1 second',
                completed_at=CASE WHEN %s THEN now() ELSE NULL END,
                last_error_code=CASE WHEN %s THEN NULL ELSE 'processing_failed' END,
                lease_token=NULL,lease_until=NULL WHERE job_id=%s AND lease_token=%s AND status='running' RETURNING job_id,correction_id''',
                (success, MAX_ATTEMPTS, success, success, job['job_id'], job['token'])).fetchone()
            # 実験ニュース取り込みの初回同期完了日時をジョブ完了と同時に固定する。
            if success and row and str(row[1] or '').startswith('experiment-evaluation:'):
                conn.execute('''UPDATE experiment.evaluation_imports i SET synced_at=COALESCE(i.synced_at,j.completed_at)
                    FROM private.correction_jobs j WHERE i.job_id=j.job_id AND j.job_id=%s
                    AND i.user_id=j.user_id AND j.status='succeeded' ''',(job['job_id'],))
            conn.execute('''UPDATE private.correction_job_leases SET lease_token=NULL,lease_until=NULL
                WHERE user_id=%s AND lease_token=%s''', (job['user_id'], job['token']))
            return bool(row)

    # 本人に必要な未完了件数だけを返す関数
    def status(self, user_id):
        from access_control import require_owner
        require_owner(user_id)
        with self.database.connection() as conn:
            return dict(conn.execute('''SELECT status,count(*) FROM private.correction_jobs
                WHERE user_id=%s AND status<>'succeeded' GROUP BY status''', (user_id,)).fetchall())

    # 本人の失敗ジョブだけを明示的に再試行待ちへ戻す関数
    def retry(self, user_id):
        from access_control import require_owner
        require_owner(user_id, write=True)
        with self.database.transaction() as conn:
            conn.execute('''UPDATE private.correction_jobs SET status='pending',attempts=0,available_at=now(),last_error_code=NULL
                WHERE user_id=%s AND status IN ('retry','dead')''', (user_id,))


# 現在版の同期と従来の共通価値観候補抽出を同じ必須保存内で予約する関数
def enqueue_revision(store, correction):
    from correction_types import allows_value_feedback
    jobs = CorrectionJobs(store.spreadsheet)
    key = correction['correction_id'] + ':' + correction['revision_id']
    jobs.enqueue(correction['user_id'], 'rag_sync', key, correction['correction_id'], correction['revision_id'])
    if allows_value_feedback(correction):
        jobs.enqueue(correction['user_id'], 'common_extract', key, correction['correction_id'], correction['revision_id'])
    return {'synced': 0, 'skipped': 0, 'failed': 0, 'errors': [], 'deferred': True}
