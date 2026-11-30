"""Streamlitの再実行・複数ユーザーで物理接続だけを共有するプロセス内プール。"""
import atexit
import hashlib
import json
import logging
import os
import threading
import time
from contextlib import ExitStack, contextmanager

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row
from psycopg_pool import ConnectionPool

from performance_metrics import Span, timed

_lock = threading.RLock()
_active = None


class SafePoolLog(logging.Filter):
    # ワーカーの接続例外に接続文字列やSQLが含まれても出力しない関数
    def filter(self, record):
        record.msg = 'PostgreSQL connection pool event (details redacted)'
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True


logging.getLogger('psycopg.pool').addFilter(SafePoolLog())


class MeasuredConnection(psycopg.Connection):
    @classmethod
    @timed('db.connect')
    # 実際の物理接続の確立だけを従来の処理名で計測する関数
    def connect(cls, *args, **kwargs):
        conn = super().connect(*args, **kwargs)
        conn._application_leases = 0
        conn._application_returned_at = None
        return conn


# 新規接続を増やさず返却前にセッション状態を完全に除去する関数
def reset_connection(conn):
    with Span('db.pool_reset'):
        conn.autocommit = True
        conn.execute('DISCARD ALL', prepare=False)
        conn.row_factory = tuple_row
        conn.isolation_level = None
        conn.read_only = None
        conn.deferrable = None
        conn.prepare_threshold = None
        conn._application_returned_at = time.perf_counter()


# 破損接続を除外し一定時間未使用だった接続だけを通信確認する関数
def check_connection(conn):
    if conn.closed or conn.broken or conn.info.transaction_status != TransactionStatus.IDLE:
        raise psycopg.OperationalError('利用できないプール接続です。')
    returned = getattr(conn, '_application_returned_at', None)
    if returned is not None and time.perf_counter() - returned >= 30:
        with Span('db.pool_healthcheck'):
            ConnectionPool.check_connection(conn)


# 待機数と接続数を有限の安全な値に制限する関数
def pool_options():
    result = {}
    for key, default, maximum in (('max_size', 4, 16), ('timeout', 15, 60), ('max_waiting', 32, 128)):
        value = int(os.environ.get('APP_DB_POOL_' + key.upper(), default))
        if not 1 <= value <= maximum:
            raise ValueError('DBプール設定が範囲外です。')
        result[key] = value
    return result


# 同じ設定のプールを再実行でも共有し資格情報変更時には旧プールを閉じる関数
def get_application_pool():
    global _active
    from migration_tools.postgres import connection_settings, validate_connection_settings
    try:
        settings = connection_settings()
        settings['application_name'] = 'news_revision_streamlit'
        validate_connection_settings(settings)
        options = pool_options()
        signature = hashlib.sha256(json.dumps([os.getpid(), settings, options], sort_keys=True).encode()).digest()
        with _lock:
            if _active and _active[0] == signature and not _active[1].closed:
                return _active[1]
            pool = ConnectionPool(kwargs=dict(settings, autocommit=True, prepare_threshold=None),
                connection_class=MeasuredConnection, min_size=0, open=False,
                check=check_connection, reset=reset_connection, name='streamlit-postgres',
                max_idle=300, max_lifetime=1800, reconnect_timeout=10, num_workers=2, **options)
            pool.open(wait=False)
            old = _active[1] if _active else None
            _active = (signature, pool)
            if old:
                old.close()
            return pool
    except Exception:
        raise RuntimeError('PostgreSQLの接続プールを準備できませんでした。設定を確認してください。') from None


# プール取得だけを計測し既存と同じcommit・rollback後に必ず接続を返す関数
@contextmanager
# 接続を借りて同じ処理の中だけで利用する関数
def application_connection():
    with ExitStack() as cleanup:
        with Span('db.pool_acquire') as span:
            pool = get_application_pool()
            conn = cleanup.enter_context(pool.connection())
            new = conn._application_leases == 0
            conn._application_leases += 1
            span.record_db_acquisition('new' if new else 'pooled')
        yield conn


# 終了時に待機中接続を閉じ利用中の接続は返却時に閉じる関数
def close_application_pool():
    global _active
    with _lock:
        active, _active = _active, None
    if active:
        active[1].close()


atexit.register(close_application_pool)
