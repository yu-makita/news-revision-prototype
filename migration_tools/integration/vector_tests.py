"""実PostgreSQL+pgvector+psycopgの統合検証。本番DSNを使用しない。"""
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import psycopg
from .runtime_tests import RuntimePostgresTests
from migration_tools.sheets_backup import BACKUP_ROOT, ROOT
from migration_tools.vector_migration import export, prepare, import_prepared, verify, activate, apply_schema
from pgvector_memory import PgVectorMemoryStore
from value_learning import persist_learning
from correction_types import effective_corrections, revise_correction
from value_models import RATINGS
from vector_embeddings import GeminiEmbedder
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(ROOT / 'tests'))
from test_pgvector_migration import ReadOnlyIndex, FixtureEmbedder


class VectorRuntimeTests(unittest.TestCase):
    # 準備後に変更された現在版を旧snapshotで切り替えない関数
    def test_gemini_changed_head_rejected(self):
        self.enable()
        client = Mock()
        client.models.embed_content.return_value = SimpleNamespace(embeddings=[SimpleNamespace(values=[1.] + [0.] * 1023)])
        target = self.directory / 'gemini'
        prepare(self.source, target, GeminiEmbedder(client=client, cache={}))
        import_prepared(self.backend, target)
        self.rag.save('s1', 'P0001', 'selection', 'near changed')
        self.assertFalse(verify(self.backend, target)['base_heads_match'])
        with patch.dict(os.environ, {'RAG_WRITES_FROZEN': '1'}), self.assertRaises(ValueError):
            activate(self.backend, target, self.index)

    # Gemini世代を別保存し承認切替まで旧検索を維持する関数
    def test_gemini_profile_staging_and_activation(self):
        self.enable()
        old_heads = self.conn.execute('SELECT current_version_id FROM rag.pgvector_heads ORDER BY user_id').fetchall()
        client = Mock()
        client.models.embed_content.return_value = SimpleNamespace(embeddings=[SimpleNamespace(values=[1.] + [0.] * 1023)])
        gemini = GeminiEmbedder(client=client, cache={})
        target = self.directory / 'gemini'
        prepare(self.source, target, gemini)
        result = import_prepared(self.backend, target)
        self.assertTrue(result['activation_ready'])
        self.assertEqual(old_heads, self.conn.execute('SELECT current_version_id FROM rag.pgvector_heads ORDER BY user_id').fetchall())
        with patch.dict(os.environ, {'RAG_WRITES_FROZEN': '1'}):
            activate(self.backend, target, self.index)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM rag.pgvector_versions').fetchone()[0], 4)
        rag = PgVectorMemoryStore(self.backend, gemini)
        self.assertEqual([h['id'] for h in rag.search('P0001', 'near', 'selection')['result']['hits']], ['s1'])
        calls = client.models.embed_content.call_count
        rag.save('gemini-reuse', 'P0001', 'selection', self.index.records[0]['metadata']['text'])
        self.assertEqual(client.models.embed_content.call_count, calls)
        self.assertTrue(verify(self.backend, self.prepared)['all_match'])

    # snapshot後の追加記憶を置き去りにする切替を拒否する関数
    def test_gemini_incomplete_coverage_rejected(self):
        self.enable()
        client = Mock()
        client.models.embed_content.return_value = SimpleNamespace(embeddings=[SimpleNamespace(values=[1.] + [0.] * 1023)])
        target = self.directory / 'gemini'
        prepare(self.source, target, GeminiEmbedder(client=client, cache={}))
        import_prepared(self.backend, target)
        self.rag.save('new-after-snapshot', 'P0001', 'selection', 'near additional')
        self.assertFalse(verify(self.backend, target)['activation_ready'])
        with patch.dict(os.environ, {'RAG_WRITES_FROZEN': '1'}), self.assertRaises(ValueError):
            activate(self.backend, target, self.index)

    # 実装済みアプリと同じローカル限定接続・全体ロールバックを準備する関数
    def setUp(self):
        RuntimePostgresTests.setUp(self)
        self.directory = Path(tempfile.mkdtemp(prefix='vector_pg_', dir=BACKUP_ROOT))
        self.source = self.directory / 'source'
        self.prepared = self.directory / 'prepared'
        self.embedder = FixtureEmbedder()
        self.index = ReadOnlyIndex()
        self.rag = PgVectorMemoryStore(self.backend, self.embedder)

    # 試験データと置換を全てロールバックする関数
    def tearDown(self):
        RuntimePostgresTests.tearDown(self)

    # 訂正fixtureを生成する関数
    def correction(self, cid='vector-c1', kind='value'):
        return RuntimePostgresTests.correction(self, cid, kind)

    # 本人評価fixtureを生成する関数
    def feedback(self, rating=RATINGS[0], index=1, text=''):
        return RuntimePostgresTests.feedback(self, rating, index, text)

    # バックアップと検索投影を作り原子投入する関数
    def stage(self):
        export(self.index, self.source)
        prepare(self.source, self.prepared, self.embedder)
        return import_prepared(self.backend, self.prepared)

    # 全件照合とsource凍結確認の後だけ検索を有効化する関数
    def enable(self):
        result = self.stage()
        with patch.dict(os.environ, {'RAG_WRITES_FROZEN': '1'}):
            activate(self.backend, self.prepared, self.index)
        return result

    # 既存表を再作成せず実DDLでvector型と制約が使えることを確認する関数
    def test_ddl_and_inactive_guard(self):
        self.assertEqual(self.conn.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()[0].split('.')[0], '0')
        with self.assertRaises(RuntimeError):
            self.rag.search('P0001', 'near', 'selection')
        with self.assertRaises(ValueError):
            apply_schema(self.backend)

    # 原ベクトル・全メタデータ・全IDを保ち同一batchの再実行を無害にする関数
    def test_archive_and_import_retry(self):
        self.index.records[0]['values'][3] = -0.0
        result = self.stage()
        self.assertTrue(result['all_match'])
        self.assertEqual(result['archive_count'], 2)
        self.assertEqual(self.conn.execute('SELECT DISTINCT dimension FROM rag.pinecone_archive').fetchall(), [(4,)])
        self.assertTrue(import_prepared(self.backend, self.prepared)['all_match'])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM rag.pgvector_versions').fetchone()[0], 2)
        self.assertTrue(verify(self.backend, self.prepared)['active_match'])

    # DBで所有者・配列・複合条件を先に絞り込み実cosine順を返す関数
    def test_similarity_filters_and_owner(self):
        self.enable()
        result = self.rag.search('P0001', 'near', 'selection', metadata_filter={'tags': {'$in': ['科学']}})
        self.assertEqual([h['id'] for h in result['result']['hits']], ['s1'])
        self.assertAlmostEqual(result['result']['hits'][0]['score'], 1.0)
        other = self.rag.search('P0002', 'near', 'selection')
        self.assertEqual([h['id'] for h in other['result']['hits']], ['s2'])
        self.assertAlmostEqual(other['result']['hits'][0]['score'], 0.0)
        hostile = self.rag.search('P0001', 'near', metadata_filter={'$or': [{'user_id': {'$eq': 'P0002'}}, {'user_id': {'$eq': 'P0001'}}]})
        self.assertEqual({h['fields']['user_id'] for h in hostile['result']['hits']}, {'P0001'})
        fields = self.rag.search('P0001', 'near', fields=['text'])
        self.assertEqual(set(fields['result']['hits'][0]['fields']), {'text'})
        missing = self.rag.search('P0001', 'near', metadata_filter={'absent': {'$exists': True}})
        self.assertEqual(missing['result']['hits'], [])

    # upsert・明示更新・論理削除を履歴付きで行い他人の同IDに触れない関数
    def test_update_delete_restore_history(self):
        self.enable()
        first = self.rag.save('fresh', 'P0001', 'selection', 'near 新規', {'tags': ['科学']})
        self.assertEqual(first, self.rag.save('fresh', 'P0001', 'selection', 'near 新規', {'tags': ['科学']}))
        second = self.rag.save('fresh', 'P0001', 'selection', 'far 更新', {'tags': ['科学']}, expected_version=first)
        self.assertNotEqual(first, second)
        with self.assertRaises(ValueError):
            self.rag.save('fresh', 'P0001', 'selection', 'near 競合', expected_version=first)
        self.assertIsNone(self.rag.fetch('P0002', 'fresh'))
        self.assertFalse(self.rag.delete('P0002', 'fresh'))
        self.assertTrue(self.rag.delete('P0001', 'fresh', second))
        self.assertIsNone(self.rag.fetch('P0001', 'fresh'))
        self.assertFalse(any(h['id'] == 'fresh' for h in self.rag.search('P0001', 'near')['result']['hits']))
        self.rag.save('fresh', 'P0001', 'selection', 'near 復元')
        self.assertEqual(self.conn.execute("SELECT count(*) FROM rag.pgvector_versions v JOIN rag.pgvector_memories m USING(user_id,memory_key) WHERE m.memory_id='fresh'").fetchone()[0], 4)
        self.rag.delete('P0001', 's1')
        self.assertTrue(verify(self.backend, self.prepared)['all_match'])

    # 未確認・否定の価値観をmetadataの偽のconfirmedで採用しない関数
    def test_values_and_revision_eligibility(self):
        self.enable()
        root = self.correction()
        items = [self.feedback(RATINGS[0], 1), self.feedback(RATINGS[2], 2)]
        persist_learning(root, items, store=self.store)
        values = [r for r in self.store.rows('individual_values', 'P0001') if r['correction_id'] == root['correction_id']]
        for value in values:
            metadata = {k: v for k, v in value.items() if k != 'user_id'}
            metadata['confirmation_status'] = 'confirmed'
            self.rag.save(value['individual_value_id'], 'P0001', 'individual_value', 'near 値', metadata)
        self.assertEqual(len(self.rag.search('P0001', 'near', 'individual_value')['result']['hits']), 1)
        self.rag.save('old-correction', 'P0001', 'dialogue_correction', 'near 訂正', {k: v for k, v in root.items() if k != 'user_id'})
        self.assertEqual(len(self.rag.search('P0001', 'near', 'dialogue_correction')['result']['hits']), 1)
        revise_correction('P0001', root['correction_id'], 'style', '柔らかく話す', expected_revision_id=root['revision_id'], input_form='instruction', store=self.store)
        self.assertFalse(self.rag.search('P0001', 'near', 'individual_value')['result']['hits'])
        self.assertFalse(self.rag.search('P0001', 'near', 'dialogue_correction')['result']['hits'])
        current = effective_corrections(self.store, 'P0001')[root['correction_id']]
        self.rag.save('new-style', 'P0001', 'style_correction', 'near 話し方', {k: v for k, v in current.items() if k != 'user_id'})
        self.assertEqual(len(self.rag.search('P0001', 'near', 'style_correction')['result']['hits']), 1)

    # 未登録ownerも原IDで保存し架空の参加者を作らず検索から外す関数
    def test_unknown_owner_preserved_but_not_searchable(self):
        self.index.records[0]['metadata']['user_id'] = 'UNKNOWN_OWNER'
        self.enable()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM rag.pinecone_archive WHERE user_id='UNKNOWN_OWNER'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM app.participants WHERE user_id='UNKNOWN_OWNER'").fetchone()[0], 0)
        self.assertFalse(self.rag.search('UNKNOWN_OWNER', 'near')['result']['hits'])
        with self.assertRaises(ValueError):
            self.rag.save('x', 'UNKNOWN_OWNER', 'selection', 'near')

    # 移行中のsource変化を検出し未照合のまま切替しない関数
    def test_activation_checks_freeze_and_fresh_source(self):
        self.stage()
        with patch.dict(os.environ, {'RAG_WRITES_FROZEN': '0'}):
            with self.assertRaises(ValueError):
                activate(self.backend, self.prepared, self.index)
        self.index.records[0]['metadata']['text'] = 'source changed'
        with patch.dict(os.environ, {'RAG_WRITES_FROZEN': '1'}):
            with self.assertRaises(ValueError):
                activate(self.backend, self.prepared, self.index)
        self.assertIsNone(self.conn.execute('SELECT active_batch FROM rag.pgvector_backend').fetchone()[0])

    # 移行の最後の照合失敗で全INSERTが戻ることを確認する関数
    def test_import_failure_atomicity(self):
        export(self.index, self.source)
        prepare(self.source, self.prepared, self.embedder)
        with patch('migration_tools.vector_migration.verify', side_effect=ValueError('fixture mismatch')):
            with self.assertRaises(ValueError):
                import_prepared(self.backend, self.prepared)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM rag.pinecone_archive').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM rag.pgvector_versions').fetchone()[0], 0)

    # 一般クライアントがarchive・ベクトル・切替マーカーを直接操作できない関数
    def test_rls_and_metadata_reservation(self):
        self.enable()
        with self.assertRaises(ValueError):
            self.rag.save('unsafe', 'P0001', 'selection', 'near', {'user_id': 'P0002'})
        for table in ('pinecone_archive', 'pgvector_versions', 'pgvector_backend'):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with self.conn.transaction():
                    self.conn.execute('SET LOCAL ROLE authenticated')
                    self.conn.execute('SELECT * FROM rag.' + table)


if __name__ == '__main__':
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(VectorRuntimeTests))
    if not result.wasSuccessful():
        print(stream.getvalue())
    print(json.dumps({'pgvector_tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors), 'local_only': True}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
