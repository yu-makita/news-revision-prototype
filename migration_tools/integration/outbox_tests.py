"""ローカルPostgreSQLだけで必須保存と永続ジョブの障害・再試行を検証する。"""
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import uuid
import psycopg
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from .runtime_tests import RuntimePostgresTests, local_connection
from correction_jobs import CorrectionJobs, worker_fence
from correction_persistence import save_news_correction
from correction_worker import run_one
from correction_types import revise_correction
from dialogue_data_interface import save_dialogue_session_result
from postgres_storage import PostgresDatabase
from value_learning import persist_learning, generate_common_candidates
from value_store import ValueStore
from migration_tools.sheets_backup import ROOT, BACKUP_ROOT
from migration_tools.vector_migration import export, prepare, import_prepared, activate
from pgvector_memory import PgVectorMemoryStore

sys.path.insert(0, str(ROOT / 'tests'))
from test_pgvector_migration import FixtureEmbedder, ReadOnlyIndex


class OutboxRuntimeTests(unittest.TestCase):
    # 共通候補の途中保存に失敗しても一部だけ残さず再試行で全件を保存する関数
    def test_common_candidates_atomic_retry(self):
        roots = [self.correction('jobs-common-a'), self.correction('jobs-common-b')]
        for root in roots:
            persist_learning(root, [self.feedback()], store=self.store)
        ids = [r['correction_id'] for r in roots]
        payload = json.dumps({'candidates': [{'value_text': '判断基準A', 'evidence_ids': ids},
                                              {'value_text': '判断基準B', 'evidence_ids': ids}]})
        original = self.store.put
        count = 0
        # 2件目の候補保存だけを失敗させる関数
        def fail_second(name, record, mutable=False):
            nonlocal count
            if name == 'common_values':
                count += 1
                if count == 2:
                    raise RuntimeError('fixture failure')
            return original(name, record, mutable)
        before = self.count('app.common_values')
        with patch.object(self.store, 'put', side_effect=fail_second), self.assertRaises(RuntimeError):
            generate_common_candidates('P0001', store=self.store, llm_fn=lambda **kwargs: payload)
        self.assertEqual(self.count('app.common_values'), before)
        self.assertEqual(len(generate_common_candidates('P0001', store=self.store, llm_fn=lambda **kwargs: payload)), 2)
        self.assertEqual(generate_common_candidates('P0001', store=self.store, llm_fn=lambda **kwargs: self.fail('duplicate API')), [])
        self.assertEqual(self.count('app.common_values'), before + 2)

    # 対話の本人評価と個別価値観も原本と同じトランザクションで保存する関数
    def test_dialogue_value_feedback_persisted_without_api(self):
        cid = 'dialogue_jobs-value_m1'
        with patch.object(ValueStore, 'sync', side_effect=AssertionError('unexpected sync')):
            self.assertTrue(save_dialogue_session_result(session_id='jobs-value', user_a_id='P0001', user_b_id='P0002',
                topic_data={'text': '話題'}, messages=[{'msg_id': 'm1', 'speaker_id': 'P0001', 'content': '元の発言'}],
                corrections=[{'msg_id': 'm1', 'correction_text': '本人の訂正', 'selected_type': 'value', 'final_type': 'value'}],
                analysis_feedback=[{'msg_id': 'm1', 'original_text': '元の発言', 'corrected_text': '本人の訂正',
                    'ai_difference_reason': '理由', 'user_final_difference_reason': '理由',
                    'feedback_items': [self.feedback()], 'user_added': '追加の価値観'}]))
        self.assertEqual(len([r for r in self.backend.records('value_feedback', 'P0001') if r['correction_id'] == cid]), 2)
        self.assertEqual(len([r for r in self.store.rows('individual_values', 'P0001') if r['correction_id'] == cid]), 2)
        self.assertEqual(self.count('private.correction_jobs'), 2)

    # 匿名クライアントや認証済みクライアントへキューを公開しない関数
    def test_private_job_access_denied(self):
        for role in ('anon', 'authenticated'):
            with self.assertRaises(psycopg.Error):
                with self.conn.transaction():
                    self.conn.execute('SET LOCAL ROLE ' + role)
                    self.conn.execute('SELECT * FROM private.correction_jobs').fetchall()

    # 最終回のクラッシュ後もrunningのまま残さず手動回復可能にする関数
    def test_last_attempt_crash_becomes_dead(self):
        persist_learning(self.correction(kind='style'), [], store=self.store)
        self.conn.execute('UPDATE private.correction_jobs SET attempts=4')
        self.assertIsNotNone(self.jobs.claim())
        self.conn.execute("UPDATE private.correction_jobs SET lease_until=now()-interval '1 second'")
        self.conn.execute("UPDATE private.correction_job_leases SET lease_until=now()-interval '1 second'")
        self.assertIsNone(self.jobs.claim())
        self.assertEqual(self.jobs.status('P0001'), {'dead': 1})
        self.jobs.retry('P0001')
        self.assertIsNotNone(self.jobs.claim())

    # 検証用DBで全研究データ変更を最後にロールバックする関数
    def setUp(self):
        RuntimePostgresTests.setUp(self)
        self.deferred = patch.dict(os.environ, {'CORRECTION_DEFERRED_SYNC_ENABLED': '1', 'RAG_BACKEND': 'pgvector'})
        self.deferred.start()
        self.jobs = CorrectionJobs(self.backend)

    # テストの接続・設定・保存データを元へ戻す関数
    def tearDown(self):
        self.deferred.stop()
        RuntimePostgresTests.tearDown(self)

    # 原文付きのニュース保存入力を生成する関数
    def news_args(self):
        return dict(user_id='P0001', session_id='jobs-session', news={'news_id': 'jobs-news', 'title': '話題'},
            opinion_candidates={'main_issue': '争点'}, prediction={'predicted_opinion_id': '1', 'predicted_opinion_text': 'AI予測'},
            response={'selected_opinion_id': 'none', 'selected_opinion_text': '', 'correction_text': '訂正原文\r\n末尾  '},
            review={'user_opinion': 'AI整理', 'difference_reason': 'AI差異'}, final_opinion='本人最終意見', final_reason='本人差異',
            feedback_items=[self.feedback()], user_added='本人の追加価値観')

    # 既存fixtureの本人評価を生成する関数
    def feedback(self, *args, **kwargs):
        return RuntimePostgresTests.feedback(self, *args, **kwargs)

    # 既存fixtureの訂正を生成する関数
    def correction(self, *args, **kwargs):
        return RuntimePostgresTests.correction(self, *args, **kwargs)

    # 件数だけを取り出し原文をログへ出さない関数
    def count(self, table):
        return RuntimePostgresTests.count(self, table)

    # 後続APIを呼ばず研究データとジョブだけを全件確定する関数
    def test_news_mandatory_and_idempotent(self):
        args = self.news_args()
        with patch.object(ValueStore, 'sync', side_effect=AssertionError('unexpected sync')):
            cid = save_news_correction(**args)
            self.assertEqual(save_news_correction(**args), cid)
        root = next(r for r in self.store.rows('correction_evidence', 'P0001') if r['correction_id'] == cid)
        self.assertEqual(root['user_corrected_text'], args['response']['correction_text'])
        self.assertEqual(root['selected_type'], 'unknown')
        self.assertEqual(root['pinecone_sync_status'], 'pending')
        feedback = self.backend.records('value_feedback', 'P0001')
        self.assertEqual(len([r for r in feedback if r['correction_id'] == cid]), 2)
        self.assertEqual(self.count('private.correction_jobs'), 2)
        self.assertEqual(self.jobs.status('P0002'), {})

    # ジョブ保存に失敗したら訂正・評価・監査原本も全て戻す関数
    def test_enqueue_failure_rolls_back_everything(self):
        tables = ('app.news_opinion_records', 'app.correction_evidence', 'app.value_feedback', 'app.individual_values',
                  'private.migration_batches', 'private.migration_raw_rows')
        before = [self.count(t) for t in tables]
        with patch.object(CorrectionJobs, 'enqueue', side_effect=RuntimeError('fixture failure')), self.assertRaises(RuntimeError):
            save_news_correction(**self.news_args())
        self.assertEqual(before, [self.count(t) for t in tables])

    # 追加DDLがない状態では必須保存を成功扱いにしない関数
    def test_missing_ddl_fails_closed(self):
        self.conn.execute('ALTER TABLE private.correction_jobs RENAME TO correction_jobs_unavailable')
        before = self.count('app.news_opinion_records')
        with self.assertRaises((RuntimeError, psycopg.Error)):
            save_news_correction(**self.news_args())
        self.assertEqual(self.count('app.news_opinion_records'), before)

    # 対話の後半で失敗しても前半だけ保存された状態を残さない関数
    def test_dialogue_all_or_nothing(self):
        args = dict(session_id='jobs-dialogue', user_a_id='P0001', user_b_id='P0002', topic_data={'text': '話題'},
            messages=[{'msg_id': 'm1', 'speaker_id': 'P0001', 'content': '元の発言'}, {'msg_id': 'm2', 'speaker_id': 'P0002', 'content': '別人'}],
            corrections=[{'msg_id': 'm1', 'correction_text': '柔らかく', 'selected_type': 'style', 'final_type': 'style', 'input_kind': 'instruction'},
                         {'msg_id': 'm2', 'correction_text': '不可', 'final_type': 'style'}], analysis_feedback=[])
        before = self.count('app.correction_evidence')
        with self.assertRaises(ValueError):
            save_dialogue_session_result(**args)
        self.assertEqual(self.count('app.correction_evidence'), before)
        self.assertEqual(self.count('private.correction_jobs'), 0)
        with patch.object(ValueStore, 'sync', side_effect=AssertionError('unexpected sync')):
            self.assertTrue(save_dialogue_session_result(**dict(args, corrections=args['corrections'][:1])))
        self.assertEqual(self.count('private.correction_jobs'), 1)

    # クラッシュ期限切れを再確保し古いワーカーの完了と書込を拒否する関数
    def test_expired_lease_fences_old_worker(self):
        persist_learning(self.correction(kind='style'), [], store=self.store)
        first = self.jobs.claim()
        self.assertIsNone(self.jobs.claim())
        self.conn.execute("UPDATE private.correction_jobs SET lease_until=now()-interval '1 second'")
        self.conn.execute("UPDATE private.correction_job_leases SET lease_until=now()-interval '1 second'")
        second = self.jobs.claim()
        self.assertEqual(first['job_id'], second['job_id'])
        self.assertNotEqual(first['token'], second['token'])
        token = worker_fence.set(lambda conn: self.jobs.fence(conn, first))
        try:
            with self.assertRaises(RuntimeError):
                with self.backend.transaction():
                    self.fail('期限切れワーカーが書込へ進みました。')
        finally:
            worker_fence.reset(token)
        self.assertFalse(self.jobs.finish(first, True))
        self.assertTrue(self.jobs.finish(second, True))

    # API失敗を再試行予定へ残し上限後も手動で回復できる関数
    def test_bounded_retry_and_manual_recovery(self):
        persist_learning(self.correction(kind='style'), [], store=self.store)
        for attempt in range(5):
            result = run_one(self.jobs, sync_fn=lambda uid, store: {'failed': 1})
            self.assertFalse(result['success'])
            self.conn.execute('UPDATE private.correction_jobs SET available_at=now()')
        self.assertEqual(self.jobs.status('P0001'), {'dead': 1})
        self.assertFalse(run_one(self.jobs)['processed'])
        self.jobs.retry('P0002')
        self.assertEqual(self.jobs.status('P0001'), {'dead': 1})
        self.jobs.retry('P0001')
        self.assertTrue(run_one(self.jobs, sync_fn=lambda uid, store: {'failed': 0})['success'])
        self.assertEqual(self.jobs.status('P0001'), {})

    # 同じ本人のジョブを保存順に処理し完了前の次ジョブを実行しない関数
    def test_fifo_and_persistence(self):
        save_news_correction(**self.news_args())
        reconnected = CorrectionJobs(self.backend)
        first = reconnected.claim()
        self.assertEqual(first['kind'], 'rag_sync')
        self.assertIsNone(reconnected.claim())
        reconnected.finish(first, True)
        second = reconnected.claim()
        self.assertEqual(second['kind'], 'common_extract')
        reconnected.finish(second, True)
        self.assertIsNone(reconnected.claim())

    # ローカルの固定ベクトルだけでpgvectorを有効にする関数
    def enable_rag(self):
        directory = Path(tempfile.mkdtemp(dir=BACKUP_ROOT))
        index, embedder = ReadOnlyIndex(), FixtureEmbedder()
        export(index, directory / 'source')
        prepare(directory / 'source', directory / 'prepared', embedder)
        import_prepared(self.backend, directory / 'prepared')
        with patch.dict(os.environ, {'RAG_WRITES_FROZEN': '1'}):
            activate(self.backend, directory / 'prepared', index)
        return PgVectorMemoryStore(self.backend, embedder)

    # 同期済みだが完了記録前に落ちても再処理でベクトルを増やさない関数
    def test_vector_write_then_crash_is_idempotent(self):
        rag = self.enable_rag()
        persist_learning(self.correction(kind='style'), [], store=self.store)
        job = self.jobs.claim()
        token = worker_fence.set(lambda conn: self.jobs.fence(conn, job))
        try:
            self.assertEqual(self.store.sync('P0001', save_fn=rag.save)['failed'], 0)
        finally:
            worker_fence.reset(token)
        count = self.count('rag.pgvector_versions')
        self.conn.execute("UPDATE private.correction_jobs SET lease_until=now()-interval '1 second'")
        self.conn.execute("UPDATE private.correction_job_leases SET lease_until=now()-interval '1 second'")
        self.assertTrue(run_one(self.jobs, sync_fn=lambda uid, store: store.sync(uid, save_fn=rag.save))['success'])
        self.assertEqual(self.count('rag.pgvector_versions'), count)

    # 未同期中に訂正種類が変わっても旧分類を検索へ戻さない関数
    def test_revision_changed_before_worker(self):
        rag = self.enable_rag()
        root = self.correction()
        persist_learning(root, [self.feedback()], store=self.store)
        revised = revise_correction('P0001', root['correction_id'], 'style', '柔らかくする',
            expected_revision_id=root['revision_id'], input_form='instruction', store=self.store)
        self.assertTrue(revised['sync']['deferred'])
        self.assertTrue(run_one(self.jobs, sync_fn=lambda uid, store: store.sync(uid, save_fn=rag.save))['success'])
        self.assertFalse(rag.search('P0001', 'near', 'individual_value')['result']['hits'])
        self.assertEqual(len(rag.search('P0001', 'near', 'style_correction')['result']['hits']), 1)


class ConcurrentOutboxTests(unittest.TestCase):
    # 別接続のワーカー同士が別ユーザーだけを同時に確保する関数
    def test_concurrent_claims(self):
        jobs = CorrectionJobs(PostgresDatabase(local_connection))
        key = 'concurrent-' + uuid.uuid4().hex
        ids = [jobs.enqueue(uid, 'rag_sync', key) for uid in ('P0001', 'P0002')]
        barrier = threading.Barrier(2)
        # 同時にジョブを取り出す関数
        def claim():
            barrier.wait(timeout=5)
            return jobs.claim()
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(lambda _: claim(), range(2)))
            self.assertEqual({r['user_id'] for r in results if r}, {'P0001', 'P0002'})
            self.assertEqual(len({r['job_id'] for r in results if r}), 2)
        finally:
            with local_connection() as conn:
                conn.execute('DELETE FROM private.correction_jobs WHERE job_id=ANY(%s::uuid[])', (ids,))
                conn.execute("DELETE FROM private.correction_job_leases WHERE user_id IN ('P0001','P0002')")


if __name__ == '__main__':
    suite = unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromTestCase(OutboxRuntimeTests),
                               unittest.defaultTestLoader.loadTestsFromTestCase(ConcurrentOutboxTests)])
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    if not result.wasSuccessful():
        print(stream.getvalue())
    print(json.dumps({'outbox_tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors), 'local_only': True}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
