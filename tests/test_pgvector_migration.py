"""外部API・実モデルを使わない、原ベクトル保全・切替ガード・検索条件の検証。"""
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from migration_tools.sheets_backup import BACKUP_ROOT
from migration_tools.vector_migration import export, load_export, prepare, load_prepared
from vector_embeddings import validated_vector, vector_hash, profile_id, embedding_configuration, LocalE5Embedder
from vector_filters import compile_filter


class ReadOnlyIndex:
    # 小さな原ベクトルと全メタデータを持つ読取専用インデックスを作る関数
    def __init__(self, records=None):
        self.records = records or [
            {'namespace': 'user-memories', 'id': 's1', 'values': [0.1, -0.2, 0.3, 0.4],
             'metadata': {'user_id': 'P0001', 'memory_type': 'selection', 'text': 'near 原文\r\n  ', 'tags': ['科学', '生活']}, 'sparse_values': None},
            {'namespace': 'P0002', 'id': 's2', 'values': [0.5, 0.6, 0.7, 0.8],
             'metadata': {'user_id': 'P0002', 'memory_type': 'selection', 'text': 'far 別人'}, 'sparse_values': {'indices': [1], 'values': [0.25]}},
        ]
        self.fail_fetch = False

    # 全namespaceと件数を返す関数
    def describe_index_stats(self):
        namespaces = {}
        for r in self.records:
            namespaces.setdefault(r['namespace'], {'vector_count': 0})['vector_count'] += 1
        return {'dimension': 4, 'total_vector_count': len(self.records), 'namespaces': namespaces}

    # namespaceごとの全IDをページで返す関数
    def list(self, namespace, **kwargs):
        ids = [r['id'] for r in self.records if r['namespace'] == namespace]
        for mid in ids:
            yield [mid]

    # 元のベクトル値・全メタデータを返す関数
    def fetch(self, ids, namespace, **kwargs):
        rows = {r['id']: {'id': r['id'], 'values': list(r['values']), 'metadata': copy.deepcopy(r['metadata']),
                         'sparse_values': copy.deepcopy(r['sparse_values'])}
                for r in self.records if r['namespace'] == namespace and r['id'] in ids}
        return {'namespace': namespace, 'vectors': {} if self.fail_fetch else rows}


class FixtureEmbedder:
    # 実モデルと同じ次元で、予測可能な距離を持つ試験専用設定を作る関数
    def __init__(self):
        self.configuration = {'provider': 'test_fixture_only', 'model': 'fixture', 'revision': '0' * 40,
                              'dimensions': 1024, 'query_prefix': 'query: ', 'document_prefix': 'passage: ', 'normalize': True}
        self.profile_id = profile_id(self.configuration)

    # near/farの距離が明確な試験ベクトルを返す関数
    def encode(self, text, task):
        values = [0.0] * 1024
        values[1 if 'far' in text else 0] = 1.0
        return values


class PgVectorPreparationTests(unittest.TestCase):
    # Git除外済みの試験出力先を作り、本番APIを禁止する関数
    def setUp(self):
        BACKUP_ROOT.mkdir(exist_ok=True)
        self.directory = Path(tempfile.mkdtemp(prefix='vector_unit_', dir=BACKUP_ROOT))
        self.source = self.directory / 'source'
        self.prepared = self.directory / 'prepared'

    # 共有と個人別namespaceを全件保存し原文・疎ベクトルも失わない関数
    def test_export_all_namespaces_and_original_vectors(self):
        index = ReadOnlyIndex()
        original_stats = index.describe_index_stats
        index.describe_index_stats = lambda: dict(original_stats(), response_info={'request_id': os.urandom(8).hex()})
        result = export(index, self.source)
        manifest, records = load_export(self.source)
        self.assertTrue(result['stable_two_reads'])
        self.assertEqual(manifest['inventory']['total'], 2)
        self.assertEqual(manifest['inventory']['namespace_count'], 2)
        self.assertEqual(next(r for r in records if r['id'] == 's1')['metadata']['text'], 'near 原文\r\n  ')
        self.assertEqual(next(r for r in records if r['id'] == 's2')['sparse_values'], {'indices': [1], 'values': [0.25]})

    # fetchの欠落を成功扱いせず停止する関数
    def test_missing_fetch_stops_backup(self):
        index = ReadOnlyIndex()
        index.fail_fetch = True
        with self.assertRaises(ValueError):
            export(index, self.source)

    # バックアップ改変を検出する関数
    def test_tampered_backup_rejected(self):
        export(ReadOnlyIndex(), self.source)
        with (self.source / 'vectors.jsonl').open('ab') as stream:
            stream.write(b' ')
        with self.assertRaises(ValueError):
            load_export(self.source)

    # 原ベクトル4次元と検索用1024次元を別々に保持する関数
    def test_new_embedding_space_does_not_replace_source(self):
        export(ReadOnlyIndex(), self.source)
        before = (self.source / 'vectors.jsonl').read_bytes()
        prepare(self.source, self.prepared, FixtureEmbedder())
        ready, _, original, active = load_prepared(self.prepared)
        self.assertTrue(ready['activation_ready'])
        self.assertEqual(len(original[0]['values']), 4)
        self.assertEqual(len(active[0]['values']), 1024)
        self.assertEqual((self.source / 'vectors.jsonl').read_bytes(), before)

    # namespaceをuser_idだと推測して欠損ownerを補わない関数
    def test_missing_owner_never_inferred(self):
        index = ReadOnlyIndex()
        index.records[0]['metadata'].pop('user_id')
        export(index, self.source)
        result = prepare(self.source, self.prepared, FixtureEmbedder())
        self.assertFalse(result['activation_ready'])
        self.assertEqual(result['archive_count'], 2)

    # 同じ本人とIDの異なるnamespaceを勝手に統合しない関数
    def test_duplicate_logical_id_blocks_activation(self):
        index = ReadOnlyIndex()
        index.records[1]['metadata']['user_id'] = 'P0001'
        index.records[1]['id'] = 's1'
        export(index, self.source)
        result = prepare(self.source, self.prepared, FixtureEmbedder())
        self.assertFalse(result['activation_ready'])
        self.assertEqual(result['archive_count'], 2)

    # 元精度をfloat32で一致させ、非有限値やゼロqueryを拒否する関数
    def test_vector_validation_and_float32_hash(self):
        self.assertEqual(vector_hash([0.1, 0.2]), vector_hash(validated_vector([0.1, 0.2])))
        for bad in ([float('nan')], [float('inf')], [True], []):
            with self.assertRaises(ValueError):
                validated_vector(bad)
        with self.assertRaises(ValueError):
            validated_vector([0, 0], require_nonzero=True)

    # 現行の複合条件をパラメーター化し識別子注入を防ぐ関数
    def test_filter_operators_and_injection(self):
        key = "x'); DROP TABLE app.participants; --"
        expression, values = compile_filter({'$and': [{key: {'$eq': '値'}}, {'$or': [
            {'confirmation_status': {'$in': ['confirmed', 'confirmed_user_text']}}, {'tag': {'$exists': False}}]}]})
        self.assertNotIn('DROP TABLE', expression)
        self.assertIn(key, values)
        self.assertIn(' OR ', expression)
        with self.assertRaises(ValueError):
            compile_filter({'x': {'$regex': '.*'}})

    # モデルは固定commitがなければ使用せず未知世代の混用を防ぐ関数
    def test_model_revision_is_required(self):
        with patch('vector_embeddings.setting', return_value='main'):
            with self.assertRaises(ValueError):
                embedding_configuration()

    # pgvector切替時はPineconeクライアントを生成しない関数
    def test_facade_pgvector_has_no_pinecone_calls(self):
        import pinecone_client
        store = Mock()
        with patch.dict(os.environ, {'RAG_BACKEND': 'pgvector', 'RAG_WRITES_FROZEN': '0'}), \
                patch('pgvector_memory.PgVectorMemoryStore', return_value=store), \
                patch.object(pinecone_client, 'get_pinecone_index', side_effect=AssertionError('no Pinecone')):
            pinecone_client.save_memory('s1', 'P0001', 'selection', '本文')
            pinecone_client.search_memories('P0001', '質問', 'selection')
            pinecone_client.delete_memory('P0001', 's1')
        store.save.assert_called_once()
        store.search.assert_called_once()
        store.delete.assert_called_once()

    # freeze中とPinecone原本に対するdeleteを拒否する関数
    def test_freeze_and_source_delete_guards(self):
        import pinecone_client
        with patch.dict(os.environ, {'RAG_BACKEND': 'pinecone', 'RAG_WRITES_FROZEN': '1'}), \
                patch.object(pinecone_client, 'get_pinecone_index') as index:
            with self.assertRaises(RuntimeError):
                pinecone_client.save_memory('s1', 'P0001', 'selection', '本文')
            index.assert_not_called()
        with patch.dict(os.environ, {'RAG_BACKEND': 'pinecone', 'RAG_WRITES_FROZEN': '0'}):
            with self.assertRaises(ValueError):
                pinecone_client.delete_memory('P0001', 's1')

    # 共有namespaceで検索しても所有者条件をサーバーに渡す関数
    def test_shared_namespace_enforces_owner(self):
        import pinecone_client
        with patch.dict(os.environ, {'RAG_BACKEND': 'pinecone', 'PINECONE_NAMESPACE': 'user-memories'}), \
                patch.object(pinecone_client, 'get_pinecone_index') as factory:
            pinecone_client.search_memories('P0001', '話題', metadata_filter={'user_id': {'$eq': 'P0002'}})
            call = factory.return_value.search.call_args.kwargs
        self.assertEqual(call['namespace'], 'user-memories')
        self.assertEqual(call['query']['filter']['$and'][0], {'user_id': {'$eq': 'P0001'}})


if __name__ == '__main__':
    unittest.main()
