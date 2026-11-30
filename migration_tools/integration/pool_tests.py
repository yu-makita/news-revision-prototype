"""一時localhost PostgreSQLだけで実psycopg_poolを検証する。実データは変更しない。"""
import io
import json
import os
import unittest
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from unittest.mock import patch

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
import performance_metrics as metrics
import postgres_pool as pooling
from postgres_storage import PostgresDatabase, _connection
from .runtime_tests import local_connection


class PoolRuntimeTests(unittest.TestCase):
    # 同時利用でも貸出を共有せず本人条件とContextを別々に保つ関数
    def test_concurrent_users_are_separate(self):
        ready, release, second_started = threading.Event(), threading.Event(), threading.Event()
        # 最初の利用者が貸出を保持する関数
        def first_user():
            with self.backend.connection() as conn:
                conn.execute("SELECT set_config('request.jwt.claim.sub','00000000-0000-4000-8000-000000000001',false)")
                own = conn.execute('SELECT user_id FROM app.participants WHERE user_id=%s', ('P0001',)).fetchone()[0]
                ready.set()
                if not release.wait(5):
                    raise RuntimeError('fixture synchronization timeout')
            return own, _connection.get()
        # 別利用者は返却されるまで待ち他人のセッション状態を受け取らない関数
        def second_user():
            second_started.set()
            with self.backend.connection() as conn:
                jwt = conn.execute("SELECT current_setting('request.jwt.claim.sub',true)").fetchone()[0]
                own = conn.execute('SELECT user_id FROM app.participants WHERE user_id=%s', ('P0002',)).fetchone()[0]
            return own, jwt, _connection.get()
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(first_user)
            try:
                self.assertTrue(ready.wait(5))
                second = executor.submit(second_user)
                self.assertTrue(second_started.wait(5))
                with self.assertRaises(TimeoutError):
                    second.result(timeout=.05)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5), ('P0001', None))
            result = second.result(timeout=5)
            self.assertEqual(result[0], 'P0002')
            self.assertIn(result[1], (None, ''))
            self.assertIsNone(result[2])

    # 本番設定を使わず検証DB識別子を確認して最大1接続のプールを準備する関数
    def setUp(self):
        if os.environ.get('RUNTIME_PG_INTEGRATION') != 'isolated_fixture':
            raise RuntimeError('ローカル統合試験専用です。')
        with local_connection():
            pass
        self.events = []
        self.telemetry = patch.object(metrics, 'emit', side_effect=self.events.append)
        self.telemetry.start()
        self.pool = ConnectionPool(kwargs=dict(host='127.0.0.1', port=55437, dbname='postgres', user='postgres',
            sslmode='disable', autocommit=True, connect_timeout=5, prepare_threshold=None,
            application_name='isolated_pool_fixture'), connection_class=pooling.MeasuredConnection,
            min_size=0, max_size=1, timeout=2, max_waiting=2, open=True, num_workers=1,
            check=pooling.check_connection, reset=pooling.reset_connection, reconnect_timeout=1)
        self.get_pool = patch.object(pooling, 'get_application_pool', return_value=self.pool)
        self.get_pool.start()
        self.backend = PostgresDatabase()

    # プールとワーカーを終了し検証用置換を戻す関数
    def tearDown(self):
        self.pool.close()
        self.get_pool.stop()
        self.telemetry.stop()
        self.assertIsNone(_connection.get())

    # 複数DBインスタンスの12回取得でも物理接続が1回で済むことを検証する関数
    def test_twelve_acquisitions_one_physical_connection(self):
        with metrics.user_action('opinions.generate_predict'):
            for _ in range(12):
                with PostgresDatabase().connection() as conn:
                    self.assertEqual(conn.execute('SELECT 1').fetchone(), (1,))
        action = next(e for e in reversed(self.events) if e['kind'] == 'action')
        self.assertEqual(action['db_connection_counts'], {'new': 1, 'pooled': 11, 'context': 0})
        self.assertEqual(self.pool.get_stats()['connections_num'], 1)
        self.assertEqual(len([e for e in self.events if e['operation'] == 'db.connect']), 1)

    # 同一操作の入れ子は1接続を使い外へ未完了トランザクションを出さない関数
    def test_nested_transaction_uses_same_lease(self):
        with self.backend.transaction() as first:
            with PostgresDatabase().transaction() as second:
                self.assertIs(first, second)
                self.assertEqual(second.execute('SELECT 1').fetchone(), (1,))
        self.assertEqual(self.pool.get_stats()['requests_num'], 1)

    # SQLエラーで明示・暗黙トランザクションを戻して次の利用を正常化する関数
    def test_rollback_and_retry(self):
        with self.assertRaises(RuntimeError):
            with self.backend.connection() as conn:
                conn.execute('BEGIN')
                conn.execute('CREATE TEMP TABLE pool_rollback_fixture(value integer)')
                conn.execute('SELECT 1/0')
        with self.backend.connection() as conn:
            self.assertEqual(conn.execute("SELECT to_regclass('pg_temp.pool_rollback_fixture')").fetchone(), (None,))
            self.assertEqual(conn.execute('SELECT 1').fetchone(), (1,))

    # 別利用者へrole・設定・一時表・row_factoryを持ち越さない関数
    def test_session_reset_between_users(self):
        with self.backend.connection() as conn:
            conn.execute('CREATE TEMP TABLE pool_session_fixture(value integer)')
            conn.execute("SELECT set_config('request.jwt.claim.sub','00000000-0000-4000-8000-000000000001',false)")
            conn.execute('SET ROLE authenticated')
            conn.row_factory = dict_row
        with self.backend.connection() as conn:
            self.assertEqual(conn.execute('SELECT current_user').fetchone(), ('postgres',))
            self.assertIn(conn.execute("SELECT current_setting('request.jwt.claim.sub', true)").fetchone()[0], (None, ''))
            self.assertEqual(conn.execute("SELECT to_regclass('pg_temp.pool_session_fixture')").fetchone(), (None,))
            self.assertTrue(conn.autocommit)
            self.assertIsNone(conn.prepare_threshold)

    # キャンセルに相当するBaseExceptionでも返却し次の操作を妨げない関数
    def test_cancel_returns_connection(self):
        class Cancelled(BaseException):
            pass
        with self.assertRaises(Cancelled):
            with self.backend.connection() as conn:
                conn.execute('BEGIN')
                raise Cancelled()
        with self.backend.connection() as conn:
            self.assertEqual(conn.execute('SELECT 1').fetchone(), (1,))

    # 破損・明示閉鎖した接続を再配布せず置換する関数
    def test_closed_connection_replaced(self):
        with self.backend.connection() as first:
            first.close()
        with self.backend.connection() as second:
            self.assertIsNot(first, second)
            self.assertEqual(second.execute('SELECT 1').fetchone(), (1,))
        self.assertEqual(self.pool.get_stats()['connections_num'], 2)

    # 別の利用者が借りている間は有限時間で失敗し返却後に復帰する関数
    def test_busy_pool_timeout(self):
        self.pool.timeout = .1
        with self.pool.connection():
            with self.assertRaises(RuntimeError):
                with self.backend.connection():
                    self.fail('貸出上限を超えて接続しました。')
        with self.backend.connection() as conn:
            self.assertEqual(conn.execute('SELECT 1').fetchone(), (1,))


if __name__ == '__main__':
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(PoolRuntimeTests))
    if not result.wasSuccessful():
        print(stream.getvalue())
    print(json.dumps({'pool_tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors), 'local_only': True}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
