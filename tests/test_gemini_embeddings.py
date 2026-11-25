"""Gemini Embeddingを外部通信なしで検証する。"""
import math
import unittest
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from vector_embeddings import GeminiEmbedder, create_embedder, gemini_configuration
from migration_tools.sheets_backup import BACKUP_ROOT
from migration_tools.vector_migration import export, prepare, load_prepared
from test_pgvector_migration import ReadOnlyIndex


class GeminiEmbeddingTests(unittest.TestCase):
    # 66件の試験原本を保持して全件を別世代に準備する関数
    def test_prepare_66_synthetic_records(self):
        BACKUP_ROOT.mkdir(exist_ok=True)
        directory = Path(tempfile.mkdtemp(dir=BACKUP_ROOT))
        records = [{'namespace': 'fixture', 'id': 'id-' + str(i), 'values': [1., 0., 0., 0.],
                    'metadata': {'user_id': 'P0001', 'memory_type': 'selection', 'text': 'synthetic ' + str(i)}, 'sparse_values': None} for i in range(66)]
        source = directory / 'source'
        manifest = export(ReadOnlyIndex(records), source)
        original = (source / 'vectors.jsonl').read_bytes()
        embedder, client = self.embedder()
        result = prepare(source, directory / 'prepared', embedder)
        self.assertEqual(result['archive_count'], 66)
        self.assertEqual(result['active_count'], 66)
        self.assertEqual(client.models.embed_content.call_count, 66)
        self.assertNotEqual(result['batch_id'], manifest['batch_id'])
        self.assertEqual(result['strategy'], 'new_profile')
        self.assertEqual(original, (source / 'vectors.jsonl').read_bytes())
        self.assertEqual(len(load_prepared(directory / 'prepared')[3]), 66)

    # 専用キャッシュを再利用し原文や本人IDを記録しない関数
    def test_disk_cache(self):
        BACKUP_ROOT.mkdir(exist_ok=True)
        path = Path(tempfile.mkdtemp(dir=BACKUP_ROOT)) / 'test.embedding-cache.json'
        embedder, client = self.embedder()
        embedder.cache_path = path
        embedder.encode('private original', 'document', user_id='private-user')
        loaded = GeminiEmbedder(client=client, cache={}, cache_path=path)
        loaded.encode('private original', 'document', user_id='private-user')
        self.assertEqual(client.models.embed_content.call_count, 1)
        self.assertNotIn('private', path.read_text(encoding='utf-8'))
        payload = json.loads(path.read_bytes())
        next(iter(payload['entries'].values()))['hash'] = 'invalid'
        path.write_text(json.dumps(payload), encoding='utf-8')
        with self.assertRaises(RuntimeError):
            GeminiEmbedder(client=client, cache={}, cache_path=path).encode('private original', 'document', user_id='private-user')

    # 通信しないSDK応答を作成する関数
    def embedder(self, values=None):
        client = Mock()
        client.models.embed_content.return_value = SimpleNamespace(embeddings=[SimpleNamespace(values=values if values is not None else [3., 4.] + [0.] * 1022)])
        return GeminiEmbedder(client=client, cache={}), client

    # task・モデル・次元と手動L2正規化を確認する関数
    def test_tasks_and_normalization(self):
        embedder, client = self.embedder()
        values = embedder.encode('原文', 'document', user_id='P0001')
        self.assertAlmostEqual(values[0], .6)
        self.assertAlmostEqual(math.fsum(v*v for v in values), 1., places=6)
        embedder.encode('原文', 'query', user_id='P0001')
        calls = client.models.embed_content.call_args_list
        self.assertEqual([c.kwargs['config'].task_type for c in calls], ['RETRIEVAL_DOCUMENT', 'RETRIEVAL_QUERY'])
        self.assertTrue(all(c.kwargs['model'] == 'gemini-embedding-001' and c.kwargs['contents'] == '原文' and c.kwargs['config'].output_dimensionality == 1024 for c in calls))

    # 本人とtaskを分離して同じ文章の再送信を防ぐ関数
    def test_cache_scope_and_metrics(self):
        embedder, client = self.embedder()
        first = embedder.encode('same', 'document', user_id='P0001')
        first[0] = 99
        self.assertLess(embedder.encode('same', 'document', user_id='P0001')[0], 1)
        embedder.encode('same', 'document', user_id='P0002')
        embedder.encode('same', 'query', user_id='P0001')
        self.assertEqual(client.models.embed_content.call_count, 3)
        self.assertEqual(embedder.stats()['cache_hits'], 1)
        self.assertEqual(embedder.stats()['api_calls'], 3)
        self.assertGreaterEqual(embedder.stats()['api_seconds'], 0)

    # 異常応答を再試行せず保存しない関数
    def test_invalid_responses(self):
        for values in ([0.] * 1024, [1.], [float('nan')] * 1024, [float('inf')] * 1024):
            embedder, client = self.embedder(values)
            with self.assertRaises(RuntimeError):
                embedder.encode('text', 'document', user_id='P0001')
            self.assertEqual(client.models.embed_content.call_count, 1)
            self.assertFalse(embedder.cache)

    # SDKの例外本文や原文を公開しない関数
    def test_failure_redacted_without_retry(self):
        embedder, client = self.embedder()
        client.models.embed_content.side_effect = RuntimeError('secret personal text')
        with self.assertRaises(RuntimeError) as error:
            embedder.encode('personal text', 'query', user_id='P0001')
        self.assertNotIn('personal', str(error.exception))
        self.assertEqual(client.models.embed_content.call_count, 1)
        self.assertEqual(embedder.stats()['errors'], 1)

    # 所有者不明のAPI呼び出しを防ぐ関数
    def test_owner_required(self):
        embedder, client = self.embedder()
        with self.assertRaises(ValueError):
            embedder.encode('text', 'query', user_id='')
        client.models.embed_content.assert_not_called()

    # 有限タイムアウトとSDK再試行禁止を確認する関数
    def test_sdk_options(self):
        from google import genai
        embedder = GeminiEmbedder(cache={})
        with patch('vector_embeddings.setting', return_value='test-only'), patch.object(genai, 'Client') as factory:
            factory.return_value.__enter__.return_value.models.embed_content.return_value = SimpleNamespace(embeddings=[SimpleNamespace(values=[1.] + [0.] * 1023)])
            embedder.encode('text', 'query', user_id='P0001')
        options = factory.call_args.kwargs['http_options']
        self.assertEqual(options.timeout, 30000)
        self.assertEqual(options.retry_options.attempts, 1)

    # 生成だけではモデルもAPIも読み込まない関数
    def test_factory_lazy_and_profile(self):
        with patch.object(GeminiEmbedder, 'call_api', side_effect=AssertionError('unexpected API')):
            self.assertEqual(create_embedder().configuration, gemini_configuration())


if __name__ == '__main__':
    unittest.main()
