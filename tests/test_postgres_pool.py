"""本番接続なしでプール共有・計測・設定検証・既存接続互換性を検証する。"""
import json
import logging
import os
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock, patch

import psycopg
from psycopg.pq import TransactionStatus
import performance_metrics as metrics
import postgres_pool as pooling
from postgres_storage import PostgresDatabase, _connection
from performance_report import summarize


class PostgresPoolTests(unittest.TestCase):
    # 秘密情報を含まない検証用設定を作成する関数
    def settings(self):
        return dict(host='example.invalid', port='5432', dbname='postgres', user='fixture',
                    password='private-password', sslmode='verify-full', connect_timeout='15')

    # 再実行相当の別インスタンスも同じプロセスのプールを共有する関数
    def test_registry_reuses_and_rotates(self):
        first, second = Mock(closed=False), Mock(closed=False)
        with patch.object(pooling, '_active', None), patch('migration_tools.postgres.connection_settings', return_value=self.settings()) as settings, \
                patch.object(pooling, 'ConnectionPool', side_effect=[first, second]) as factory:
            self.assertIs(pooling.get_application_pool(), first)
            self.assertIs(pooling.get_application_pool(), first)
            self.assertEqual(factory.call_count, 1)
            settings.return_value = dict(self.settings(), password='different-private-password')
            self.assertIs(pooling.get_application_pool(), second)
            first.close.assert_called_once()
            first.open.assert_called_once_with(wait=False)
            config = factory.call_args.kwargs
            self.assertEqual(config['min_size'], 0)
            self.assertEqual(config['kwargs']['prepare_threshold'], None)
            self.assertTrue(config['kwargs']['autocommit'])
            self.assertEqual(config['kwargs']['sslmode'], 'verify-full')

    # TLSを弱める設定や上限外設定では接続プールも作成しない関数
    def test_invalid_configuration_fails_closed(self):
        for settings in (dict(self.settings(), sslmode='require'), dict(self.settings(), host='postgresql://private-password')):
            with patch('migration_tools.postgres.connection_settings', return_value=settings), patch.object(pooling, 'ConnectionPool') as factory:
                with self.assertRaises(RuntimeError) as error:
                    pooling.get_application_pool()
                self.assertNotIn('private-password', str(error.exception))
                factory.assert_not_called()
        for value in ('0', '-1', '100', 'private-invalid'):
            with patch.dict(os.environ, {'APP_DB_POOL_MAX_SIZE': value}):
                with self.assertRaises(ValueError):
                    pooling.pool_options()

    # 物理接続の初回利用とプール再取得とContext内再利用を区別する関数
    def test_default_backend_leases_and_context_reuse(self):
        conn = SimpleNamespace(_application_leases=0)
        pool = Mock()
        returned = []
        # 返却を確認できる通信しない貸出を作成する関数
        @contextmanager
        # 使用後に必ず返却する関数
        def lease():
            try:
                yield conn
            finally:
                returned.append(True)
        pool.connection.side_effect = lease
        events = []
        with patch.object(pooling, 'get_application_pool', return_value=pool), patch.object(metrics, 'emit', side_effect=events.append):
            with metrics.user_action('correction.save'):
                with PostgresDatabase().connection() as first:
                    with PostgresDatabase().connection() as nested:
                        self.assertIs(first, nested)
                with PostgresDatabase().connection():
                    pass
        self.assertEqual(len(returned), 2)
        self.assertIsNone(_connection.get())
        self.assertEqual(events[-1]['db_connection_counts'], {'new': 1, 'pooled': 1, 'context': 1})
        self.assertEqual(summarize(map(json.dumps, events))[0]['db_connection_counts'], events[-1]['db_connection_counts'])

    # 任意の例外でもContextを戻し接続を返し機密例外本文をログに出さない関数
    def test_failure_returns_lease_and_resets_context(self):
        conn = SimpleNamespace(_application_leases=0)
        returned = []
        # 例外時の返却を追跡する関数
        @contextmanager
        # 接続使用を終了する関数
        def lease():
            try:
                yield conn
            finally:
                returned.append(True)
        pool = Mock()
        pool.connection.side_effect = lease
        with patch.object(pooling, 'get_application_pool', return_value=pool), self.assertRaisesRegex(ValueError, 'original'):
            with PostgresDatabase().connection():
                raise ValueError('original')
        self.assertEqual(returned, [True])
        self.assertIsNone(_connection.get())

    # 明示注入した移行・バッチ接続を勝手にプールへ切り替えない関数
    def test_injected_factory_unchanged(self):
        factory = MagicMock()
        backend = PostgresDatabase(factory)
        with patch.object(pooling, 'get_application_pool', side_effect=AssertionError('unexpected pool')):
            with backend.connection():
                pass
        factory.assert_called_once()

    # 返却時のセッション・トランザクション属性を既定値へ戻す関数
    def test_reset_clears_session(self):
        conn = Mock()
        pooling.reset_connection(conn)
        conn.execute.assert_called_once_with('DISCARD ALL', prepare=False)
        self.assertTrue(conn.autocommit)
        self.assertIsNone(conn.prepare_threshold)
        self.assertIsNone(conn.isolation_level)
        self.assertIsNone(conn.read_only)
        self.assertIsNone(conn.deferrable)

    # 正常な短期再利用では余分なpingを増やさず古い接続だけ確認する関数
    def test_health_check_only_after_idle(self):
        conn = SimpleNamespace(closed=False, broken=False, info=SimpleNamespace(transaction_status=TransactionStatus.IDLE), _application_returned_at=95.)
        with patch.object(pooling.time, 'perf_counter', return_value=100.), patch.object(pooling.ConnectionPool, 'check_connection') as check:
            pooling.check_connection(conn)
            check.assert_not_called()
            conn._application_returned_at = 0.
            pooling.check_connection(conn)
            check.assert_called_once_with(conn)
            conn.closed = True
            with self.assertRaises(psycopg.OperationalError):
                pooling.check_connection(conn)

    # ワーカーの接続ログから秘密値やSQLを取り除く関数
    def test_worker_log_redaction(self):
        record = logging.LogRecord('psycopg.pool', logging.ERROR, '', 1, 'private-password %s', ('private-sql',), None)
        pooling.SafePoolLog().filter(record)
        self.assertNotIn('private', logging.Formatter().format(record))


if __name__ == '__main__':
    unittest.main()
