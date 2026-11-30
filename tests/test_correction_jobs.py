"""本番API・DBなしで後続処理の境界と障害時の契約を検証する。"""
import json
import unittest
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch

import correction_jobs as jobs
import performance_metrics as metrics
from correction_worker import run_one
from postgres_storage import PostgresDatabase


class CorrectionJobTests(unittest.TestCase):
    # COMMIT後にだけ保存結果を返し例外時は成功を返さない関数
    def test_commit_before_return_and_rollback_on_failure(self):
        events = []
        backend = Mock(spec=PostgresDatabase)
        # コミットとロールバックを追跡する関数
        @contextmanager
        # 保存処理の終了を再現する関数
        def transaction():
            try:
                yield
            except Exception:
                events.append('rollback')
                raise
            else:
                events.append('commit')
        backend.transaction.side_effect = transaction
        @jobs.atomic_deferred_save
        # 必須保存の結果を返す関数
        def save(fail=False):
            events.append('save')
            if fail:
                raise ValueError('original')
            return 'saved'
        with patch.object(jobs, 'deferred_enabled', return_value=True), patch.object(jobs, 'validate_deferred_configuration'), \
                patch('database.get_spreadsheet', return_value=backend):
            self.assertEqual(save(), 'saved')
            self.assertEqual(events, ['save', 'commit'])
            with self.assertRaisesRegex(ValueError, 'original'):
                save(True)
            self.assertEqual(events[-2:], ['save', 'rollback'])

    # フラグ無効時には既存の保存経路へ接続や処理を追加しない関数
    def test_disabled_keeps_old_path(self):
        @jobs.atomic_deferred_save
        # 既存処理をそのまま返す関数
        def save():
            return 7
        with patch.object(jobs, 'deferred_enabled', return_value=False), patch('database.get_spreadsheet', side_effect=AssertionError('unexpected DB')):
            self.assertEqual(save(), 7)

    # 非対応構成で原本だけを不完全に保存しない関数
    def test_requires_v2_and_pgvector(self):
        for schema, backend in ((False, 'pgvector'), (True, 'pinecone')):
            with patch('value_learning.schema_enabled', return_value=schema), patch('pinecone_client.rag_backend', return_value=backend):
                with self.assertRaises(ValueError):
                    jobs.validate_deferred_configuration()

    # 通信せず処理できるワーカー用のジョブ境界を生成する関数
    def fake_jobs(self, kind='rag_sync'):
        queue = Mock()
        queue.database.transaction.side_effect = nullcontext
        queue.claim.return_value = {'user_id': 'P0001', 'job_id': 'fixture', 'kind': kind, 'token': 'opaque-token'}
        queue.finish.return_value = True
        return queue

    # 通常処理ではジョブの本人だけを同期して実行権限を戻す関数
    def test_worker_success_and_owner(self):
        queue = self.fake_jobs()
        called = []
        # 実行中だけ権限がセットされることを確認する関数
        def sync(uid, store):
            self.assertIsNotNone(jobs.worker_fence.get())
            called.append(uid)
            return {'failed': 0}
        with patch('pinecone_client.rag_backend', return_value='pgvector'):
            self.assertTrue(run_one(queue, sync_fn=sync)['success'])
        self.assertEqual(called, ['P0001'])
        self.assertIsNone(jobs.worker_fence.get())
        queue.finish.assert_called_once_with(queue.claim.return_value, True)

    # API障害の原文やキーをログと結果へ出さず再試行状態へ渡す関数
    def test_worker_failure_is_redacted(self):
        queue = self.fake_jobs()
        events = []
        with patch('pinecone_client.rag_backend', return_value='pgvector'), patch.object(metrics, 'emit', side_effect=events.append):
            result = run_one(queue, sync_fn=Mock(side_effect=RuntimeError('private correction API-key')))
        self.assertFalse(result['success'])
        queue.finish.assert_called_once_with(queue.claim.return_value, False)
        self.assertNotIn('private', json.dumps([events, result]))
        self.assertIsNone(jobs.worker_fence.get())

    # 強制終了時に虚偽の完了記録を作らずlease回収へ任せる関数
    def test_worker_interrupted_keeps_job_recoverable(self):
        class Cancelled(BaseException):
            pass
        queue = self.fake_jobs()
        with patch('pinecone_client.rag_backend', return_value='pgvector'), self.assertRaises(Cancelled):
            run_one(queue, sync_fn=Mock(side_effect=Cancelled()))
        queue.finish.assert_not_called()
        self.assertIsNone(jobs.worker_fence.get())

    # 後続処理をPineconeへ誤って書き込まない関数
    def test_worker_rejects_old_backend(self):
        queue = self.fake_jobs()
        with patch('pinecone_client.rag_backend', return_value='pinecone'), self.assertRaises(ValueError):
            run_one(queue)
        queue.claim.assert_not_called()


if __name__ == '__main__':
    unittest.main()
