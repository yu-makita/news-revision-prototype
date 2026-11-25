"""外部RSS・LLM・本番DBを使わない日次ニュースバッチ検証。"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch, Mock

import daily_news_batch as batch
from daily_news_storage import connect_batch, save_daily_news


class DailyNewsBatchTests(unittest.TestCase):
    # バッチの全外部依存を置換し結果と出力だけを返す関数
    def run_batch(self, *, failure=None, dry_run=False, summary_failure=False, rss_failure=False):
        news = [{'news_id': 'test-1', 'category': '国内', 'summary': 'RSS概要', 'ai_summary': 'AI要約'}]
        output = io.StringIO()
        with patch.object(batch, 'fetch_yahoo_news', return_value=news) as fetch, \
                patch.object(batch, 'fetch_all_article_texts'), \
                patch.object(batch, 'summarize_news_batch', side_effect=RuntimeError('private error') if summary_failure else None) as summarize, \
                patch.object(batch, 'save_daily_news', return_value={'saved_count': 0, 'skipped_count': 1}, side_effect=failure) as save, \
                redirect_stdout(output), redirect_stderr(output):
            if rss_failure:
                fetch.side_effect = RuntimeError('private error')
            result = batch.run_daily_news_batch('2099-01-01', dry_run)
        self.assertEqual(json.loads(output.getvalue().splitlines()[-1]), result)
        return result, output.getvalue(), fetch, summarize, save

    # 取得元・件数・要約経路と保存結果の集計を維持する関数
    def test_existing_pipeline_and_counts(self):
        result, _, fetch, summarize, save = self.run_batch()
        fetch.assert_called_once_with(category_rss=batch.YAHOO_NEWS_CATEGORY_RSS, per_category_limit=5, fetch_article=False)
        self.assertEqual(len(batch.YAHOO_NEWS_CATEGORY_RSS), 9)
        summarize.assert_called_once()
        save.assert_called_once()
        self.assertEqual((result['fetched_count'], result['saved_count'], result['duplicate_count'], result['failed_count']), (1, 0, 1, 0))
        self.assertGreaterEqual(result['elapsed_seconds'], 0)

    # dry-runを実保存件数に含めずDBに触れない関数
    def test_dry_run(self):
        result, _, _, _, save = self.run_batch(dry_run=True)
        save.assert_not_called()
        self.assertEqual(result['saved_count'], 0)
        self.assertEqual(result['save_result']['dry_run_skipped_count'], 1)

    # 保存失敗を成功にせずSQLや資格情報を出力しない関数
    def test_save_failure(self):
        result, output, _, _, _ = self.run_batch(failure=RuntimeError('private password sql'))
        self.assertEqual(result['status'], 'error')
        self.assertEqual((result['saved_count'], result['failed_count']), (0, 1))
        self.assertNotIn('private password', output)

    # RSS失敗時にも処理時間と失敗を集計する関数
    def test_rss_failure(self):
        result, output, _, summarize, save = self.run_batch(rss_failure=True)
        self.assertEqual(result['status'], 'error')
        self.assertEqual(result['fetched_count'], 0)
        self.assertEqual(result['failed_count'], 1)
        self.assertNotIn('private error', output)
        summarize.assert_not_called()
        save.assert_not_called()

    # 既存のRSS要約へのフォールバックを維持する関数
    def test_summary_fallback(self):
        result, _, _, _, save = self.run_batch(summary_failure=True)
        self.assertEqual(result['fallback_summary'], 1)
        self.assertEqual(save.call_args.kwargs['news_list'][0]['ai_summary'], 'RSS概要')
        self.assertEqual(result['status'], 'success')

    # CLIのエラーをActionsの失敗として通知する関数
    def test_cli_nonzero(self):
        with patch('sys.argv', ['daily_news_batch.py']), patch.object(batch, 'run_daily_news_batch', return_value={'status': 'error'}):
            with self.assertRaises(SystemExit) as error:
                batch.main()
        self.assertEqual(error.exception.code, 1)

    # ID欠損を黙って無視せず接続前に拒否する関数
    def test_missing_id_rejected(self):
        backend = Mock()
        with self.assertRaises(ValueError):
            save_daily_news([{'news_id': ''}], '2099-01-01', backend=backend)
        backend.transaction.assert_not_called()

    # TLSを弱める設定や不足設定では接続せず秘密値を返さない関数
    def test_invalid_connection(self):
        for env in ({}, {'PGSSLMODE': 'require', 'PGPASSWORD': 'private-password'}):
            with patch.dict(os.environ, env, clear=True), patch('migration_tools.postgres.connect') as connect:
                with self.assertRaises(RuntimeError) as error:
                    connect_batch()
                self.assertNotIn('private-password', str(error.exception))
                connect.assert_not_called()

    # 証明書検証付き接続を環境変数だけから生成する関数
    def test_verified_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate = Path(directory) / 'ca.crt'
            certificate.write_text('test-only', encoding='utf-8')
            env = dict(PGHOST='example.supabase.co', PGPORT='5432', PGDATABASE='postgres', PGUSER='fixture',
                       PGPASSWORD='test-only', PGSSLROOTCERT=str(certificate), PGSSLMODE='verify-full')
            with patch.dict(os.environ, env, clear=True), patch('migration_tools.postgres.connect') as connect:
                connect_batch()
            settings = connect.call_args.args[0]
            self.assertEqual(settings['sslmode'], 'verify-full')
            self.assertEqual(settings['sslrootcert'], str(certificate))
            self.assertEqual(settings['application_name'], 'news_revision_daily_news_batch')
            for mode in ('require', 'verify-ca', 'disable'):
                with patch.dict(os.environ, dict(env, PGSSLMODE=mode), clear=True), patch('migration_tools.postgres.connect') as connect:
                    with self.assertRaises(RuntimeError):
                        connect_batch()
                    connect.assert_not_called()
            with patch.dict(os.environ, env, clear=True), patch('migration_tools.postgres.connect', side_effect=RuntimeError('private password and connection string')):
                with self.assertRaises(RuntimeError) as error:
                    connect_batch()
                self.assertNotIn('private password', str(error.exception))


if __name__ == '__main__':
    unittest.main()
