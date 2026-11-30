"""計測の階層・操作・API回数・機密性を外部通信なしで検証する。"""
import io
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

import performance_metrics as metrics
from performance_report import summarize


class PerformanceMetricsTests(unittest.TestCase):
    # API失敗も1回として計数しそのまま再送信せず伝播する関数
    def test_api_failure_count(self):
        from vector_embeddings import GeminiEmbedder
        client = Mock()
        client.models.embed_content.side_effect = RuntimeError('private API error')
        events = []
        with patch.object(metrics, 'emit', side_effect=events.append):
            with self.assertRaises(RuntimeError):
                with metrics.user_action('correction.save'):
                    GeminiEmbedder(client=client, cache={}).encode('private', 'document', user_id='P0001')
        client.models.embed_content.assert_called_once()
        self.assertEqual(events[-1]['api_call_count'], 1)
        self.assertEqual(events[-1]['status'], 'failure')
        self.assertNotIn('private', json.dumps(events))

    # 未取得時間をゼロで捏造せず不正な数値も記録しない関数
    def test_missing_provider_timings(self):
        events = []
        with patch.object(metrics, 'emit', side_effect=events.append):
            with metrics.Span('groq.request', api='groq') as span:
                span.record_timings(queue_seconds=float('nan'), prompt_seconds=-1, inference_seconds=True)
        self.assertIsNone(events[0]['queue_seconds'])
        self.assertIsNone(events[0]['inference_seconds'])
        self.assertIsNone(events[0]['prompt_seconds'])
        self.assertIsNone(events[0]['server_total_seconds'])

    # 二重加算しないAPI回数と親子の排他的内訳を検証する関数
    def test_nested_totals_and_report(self):
        events = []
        with patch.object(metrics, 'emit', side_effect=events.append), patch.object(metrics.time, 'perf_counter', side_effect=[0, 1, 2, 5, 7, 10]):
            with metrics.user_action('news.recommend'):
                with metrics.Span('rag.retrieve'):
                    with metrics.Span('groq.request', api='groq') as api:
                        api.record_timings(queue_seconds=.1, inference_seconds=2.)
        root = events[-1]
        self.assertEqual(root['elapsed_seconds'], 10)
        self.assertEqual(root['exclusive_seconds'], 4)
        self.assertEqual(root['api_call_count'], 1)
        self.assertEqual(root['api_elapsed_seconds'], 3)
        self.assertEqual({e['action_id'] for e in events}, {root['span_id']})
        self.assertEqual(events[0]['parent_span_id'], events[1]['span_id'])
        report = summarize(['private unrelated line', *map(json.dumps, events)])[0]
        self.assertEqual(sum(report['exclusive_phase_seconds'].values()), 10)
        self.assertEqual(report['inference_seconds'], 2)
        self.assertEqual(report['prompt_seconds'], None)
        self.assertEqual(report['api_call_count'], 1)

    # 原文・引数・戻り値・例外本文をログに含めず例外を維持する関数
    def test_failure_and_privacy(self):
        events = []
        secret = 'private utterance password correction'
        @metrics.timed('correction.db_save')
        # 計測対象の失敗を発生させる関数
        def fail(text):
            raise ValueError(text)
        with patch.object(metrics, 'emit', side_effect=events.append):
            with self.assertRaisesRegex(ValueError, secret):
                with metrics.user_action('correction.save'):
                    fail(secret)
        self.assertEqual(events[-1]['status'], 'failure')
        self.assertEqual(events[-1]['failed_descendants'], 1)
        self.assertNotIn(secret, json.dumps(events))
        self.assertIsNone(metrics._current.get())

    # 捕捉済みの保存失敗も操作単位で失敗にする関数
    def test_caught_failure_and_report_result(self):
        events = []
        @metrics.timed('rag.sync', failed_key='failed')
        # エラー報告だけで戻る既存同期方式を再現する関数
        def sync():
            return {'failed': 1, 'errors': ['private error']}
        with patch.object(metrics, 'emit', side_effect=events.append):
            with metrics.user_action('correction.save'):
                self.assertEqual(sync()['failed'], 1)
                metrics.mark_action_failed()
        self.assertEqual(events[0]['status'], 'failure')
        self.assertEqual(events[-1]['status'], 'failure')
        self.assertNotIn('private error', json.dumps(events))

    # 別スレッドの操作の時間や回数を混ぜない関数
    def test_context_isolation(self):
        events = []
        barrier = threading.Barrier(2)
        # 同時に開始した独立操作を実行する関数
        def work():
            with metrics.user_action('dialogue.continue'):
                barrier.wait(timeout=5)
                with metrics.Span('groq.request', api='groq'):
                    pass
        with patch.object(metrics, 'emit', side_effect=events.append), ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(lambda _: work(), range(2)))
        roots = [e for e in events if e['kind'] == 'action']
        self.assertEqual(len({e['trace_id'] for e in roots}), 2)
        self.assertEqual([e['api_call_count'] for e in roots], [1, 1])

    # 通常のStreamlit再描画を失敗にせず計測状態を戻す関数
    def test_streamlit_rerun(self):
        rerun = type('RerunException', (BaseException,), {'__module__': 'streamlit.runtime.scriptrunner_utils.exceptions'})
        events = []
        with patch.object(metrics, 'emit', side_effect=events.append), self.assertRaises(rerun):
            with metrics.user_action('news.recommend'):
                raise rerun()
        self.assertEqual(events[-1]['status'], 'success')
        self.assertIsNone(metrics._current.get())

    # ログ出力障害を保存や生成の失敗にしない関数
    def test_logging_failure_does_not_affect_result(self):
        @metrics.timed('values.common.extract_save')
        # そのまま同じオブジェクトを返す関数
        def same(value):
            return value
        value = object()
        with patch.dict('os.environ', {'PERFORMANCE_LOG_ENABLED': '1'}), patch.object(metrics._logger, 'info', side_effect=OSError('log failure')):
            self.assertIs(same(value), value)

    # Groqの提供時間だけを採用してAPIパラメーターと応答を維持する関数
    def test_groq_usage_timings(self):
        from llm import groq_client
        response = SimpleNamespace(usage=SimpleNamespace(queue_time=.1, prompt_time=.2, completion_time=.3, total_time=.6),
            choices=[SimpleNamespace(message=SimpleNamespace(content=' private output '), finish_reason='stop')])
        client = Mock()
        client.chat.completions.create.return_value = response
        events = []
        with patch.dict('os.environ', {'GROQ_API_KEY': 'test-only'}), patch.object(groq_client, 'Groq', return_value=client), \
                patch.object(metrics, 'emit', side_effect=events.append), redirect_stdout(io.StringIO()):
            result = groq_client.call_llm('private prompt', json_mode=True)
        self.assertEqual(result, 'private output')
        client.chat.completions.create.assert_called_once()
        api = next(e for e in events if e['kind'] == 'api')
        self.assertEqual(api['queue_seconds'], .1)
        self.assertEqual(api['inference_seconds'], .3)
        self.assertEqual(events[-1]['api_call_count'], 1)
        self.assertNotIn('private', json.dumps(events))

    # Geminiキャッシュ利用時にはAPI回数を増やさない関数
    def test_embedding_cache_reports_zero_calls(self):
        from vector_embeddings import GeminiEmbedder
        client = Mock()
        client.models.embed_content.return_value = SimpleNamespace(embeddings=[SimpleNamespace(values=[1.] + [0.] * 1023)])
        embedder = GeminiEmbedder(client=client, cache={})
        events = []
        with patch.object(metrics, 'emit', side_effect=events.append):
            with metrics.user_action('correction.save'):
                embedder.encode('private correction', 'document', user_id='private-user')
            with metrics.user_action('correction.save'):
                embedder.encode('private correction', 'document', user_id='private-user')
        roots = [e for e in events if e['kind'] == 'action']
        self.assertEqual([e['api_call_count'] for e in roots], [1, 0])
        self.assertNotIn('private', json.dumps(events))


if __name__ == '__main__':
    unittest.main()
