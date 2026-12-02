"""Rollback-only local PostgreSQL fixtures; no production DSN or API calls."""
import io
import json
import unittest
from contextlib import contextmanager
from .runtime_tests import RuntimePostgresTests
from research_data import ResearchReader
from value_models import correction_record, individual_from_feedback
from datetime import date


class HistoryTests(unittest.TestCase):
    setUp = RuntimePostgresTests.setUp
    tearDown = RuntimePostgresTests.tearDown

    def seed(self):
        import database
        database.save_user('P_HISTORY_A', {'display_name':'同名', 'speech_style_id':'neutral'})
        database.save_user('P_HISTORY_B', {'display_name':'同名', 'speech_style_id':'frank'})
        self.conn.execute("UPDATE app.participants SET created_at='2026-12-01T14:00:00Z' WHERE user_id IN ('P_HISTORY_A','P_HISTORY_B')")
        class FixtureReader(ResearchReader):
            @contextmanager
            def read(inner):
                # Reuse the rollback-only fixture transaction. Production read() is separately tested READ ONLY.
                with inner.database.connection() as conn:
                    yield conn
        self.reader = FixtureReader(self.backend)
        self.uid = 'P_HISTORY_A'
        self.cid = 'history-news'
        self.backend.append('sessions', dict(user_id=self.uid, session_id='history-session', created_at='2026-12-01T14:59:59Z', selected_news_id='n1'))
        self.backend.append('corrections', dict(user_id=self.uid, correction_id=self.cid, session_id='history-session', news_id='n1',
            created_at='2026-12-01T15:00:00Z', ai_predicted_opinion='予測\n原文', user_final_opinion='本人の意見\n全文', user_final_difference_reason='保存した理由'))
        root = correction_record(user_id=self.uid, correction_id=self.cid, source_type='news', session_id='history-session',
            context_title='ニュース原題', context_text='保存済みニュース文脈', original_ai_text='予測\n原文', user_corrected_text='本人の意見\n全文',
            created_at='2026-12-01T15:00:00Z', selected_type='value', final_type='value')
        self.store.stage('correction_evidence', root)
        dialogue = correction_record(user_id=self.uid, correction_id='history-dialogue', source_type='dialogue', session_id='d1',
            context_title='対話テーマ', context_text='保存済み対話文脈', original_ai_text='元発言', user_corrected_text='訂正した発言',
            created_at='2026-12-01T15:00:01Z', selected_type='content', final_type='content')
        self.store.stage('correction_evidence', dialogue)
        self.backend.append('value_feedback', dict(feedback_id='history-feedback', user_id=self.uid, correction_id=self.cid,
            hypothesis_index='0', ai_hypothesis='', user_rating='', user_correction='自分で追加した価値観', created_at='2026-12-01T15:00:02Z'))
        feedback = dict(feedback_id='history-feedback', hypothesis_index=0, ai_hypothesis='', user_rating='',
                        user_correction='自分で追加した価値観', created_at='2026-12-01T15:00:02Z')
        self.store.stage('individual_values', individual_from_feedback(feedback, root))
        self.backend.append('sessions', dict(user_id='P_HISTORY_B', session_id='other', created_at='2026-12-01T15:00:03Z', selected_news_id='n1'))
        return root

    def test_dedup_order_full_text_and_user_identity(self):
        self.seed()
        result = self.reader.history(user_id=self.uid, size=100)
        rows = result['rows']
        self.assertEqual(len(rows), 5)  # registration, selection, news, dialogue, one added-value operation
        self.assertEqual(len({r['event_key'] for r in rows}),len(rows))
        news = [r for r in rows if r['kind']=='意見回答・訂正']
        self.assertEqual(len(news),1)
        self.assertEqual(news[0]['before_text'],'予測\n原文')
        self.assertEqual(news[0]['after_text'],'本人の意見\n全文')
        self.assertEqual(news[0]['reason'],'保存した理由')
        self.assertEqual(news[0]['topic'],'ニュース原題')
        self.assertEqual(len([r for r in rows if r['kind']=='追加価値観の登録']),1)
        dates = [r['event_at'] for r in rows if r['event_at']]
        self.assertEqual(dates,sorted(dates,reverse=True))
        global_rows = self.reader.history(size=100)['rows']
        self.assertEqual({r['event_key']:r for r in rows}, {r['event_key']:r for r in global_rows if r['user_id']==self.uid})
        other = self.reader.history(user_id='P_HISTORY_B')['rows']
        self.assertTrue(all(r['user_id']=='P_HISTORY_B' for r in other))

    def test_kind_jst_dates_pagination_and_count_consistency(self):
        self.seed()
        result = self.reader.history(user_id=self.uid, start=date(2026,12,2), end=date(2026,12,2), size=1)
        self.assertEqual(result['total'],3)
        second = self.reader.history(user_id=self.uid, start=date(2026,12,2), end=date(2026,12,2), size=1,page=2)
        self.assertNotEqual(result['rows'][0]['event_key'], second['rows'][0]['event_key'])
        kind = self.reader.history(user_id=self.uid,kinds=['対話訂正'])
        self.assertEqual(kind['total'],1)
        self.assertEqual(kind['rows'][0]['topic'],'対話テーマ')
        self.assertEqual(sum(self.reader.history_counts(self.uid).values()),5)

    def test_revision_is_separate_and_current_state_does_not_replace_original(self):
        root = self.seed()
        self.backend.append('correction_revisions', dict(user_id=self.uid, correction_id=self.cid, revision_id='history-revision',
            parent_revision_id=root['revision_id'], revision_number='1', selected_type='value', final_type='style',
            input_kind='instruction', user_corrected_text='丁寧に話す', created_at='2026-12-02T01:00:00Z'))
        rows = self.reader.history(user_id=self.uid,size=100)['rows']
        revision = next(r for r in rows if r['kind']=='訂正の変更履歴')
        self.assertEqual(revision['before_text'],'本人の意見\n全文')
        self.assertEqual(revision['after_text'],'丁寧に話す')
        news = next(r for r in rows if r['kind']=='意見回答・訂正')
        self.assertEqual(news['after_text'],'本人の意見\n全文')
        self.assertEqual(news['current_record']['current_fields']['user_corrected_text'],'丁寧に話す')

    def test_news_presentation_batch_is_one_event_and_keeps_all_titles(self):
        self.seed()
        for news_id, title in (('n2','保存タイトルA'),('n3','保存タイトルB')):
            self.backend.append('news_history', dict(user_id=self.uid,session_id='batch',news_id=news_id,
                shown_at='2026-12-02T01:00:00Z',title=title))
        rows = self.reader.history(user_id=self.uid,kinds=['ニュース提示'])['rows']
        self.assertEqual(len(rows),1)
        self.assertIn('保存タイトルA',rows[0]['topic'])
        self.assertIn('保存タイトルB',rows[0]['topic'])
        self.assertEqual(len(rows[0]['saved_record']['提示されたニュース']),2)

    def test_unknown_time_is_preserved_last_and_not_fabricated(self):
        self.seed()
        self.backend.append('sessions', dict(user_id=self.uid,session_id='unknown-date',created_at='元の不明日時',selected_news_id='n1'))
        rows = self.reader.history(user_id=self.uid,kinds=['ニュース選択'])['rows']
        self.assertIsNone(rows[-1]['event_at'])
        self.assertEqual(rows[-1]['recorded_at_raw'],'元の不明日時')
        raw = self.reader.page('app.news_selection_events', user_id=self.uid)['rows']
        self.assertEqual(raw[-1]['created_at'],'元の不明日時')

    def test_keyword_search_count_pagination_and_literal_wildcards(self):
        self.seed()
        result=self.reader.history(keyword='同名',size=1)
        self.assertEqual(result['total'],7)
        second=self.reader.history(keyword='同名',size=1,page=2)
        self.assertNotEqual(result['rows'][0]['event_key'],second['rows'][0]['event_key'])
        self.assertEqual(self.reader.history(user_id=self.uid,keyword='対話テーマ')['total'],1)
        self.assertEqual(self.reader.history(user_id=self.uid,keyword='ニュース原題',kinds=['意見回答・訂正'])['total'],1)
        self.assertEqual(self.reader.history(user_id=self.uid,keyword="%' OR true --")['total'],0)
        self.backend.save_basic_profile(self.uid,{'display_name':'100%_テスト'})
        self.assertEqual(self.reader.history(keyword='100%_')['total'],5)
        raw=self.reader.page('app.news_opinion_records',user_id=self.uid,keyword='100%_')
        self.assertEqual(raw['total'],1)


if __name__ == '__main__':
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(HistoryTests))
    if not result.wasSuccessful(): print(output.getvalue())
    print(json.dumps({'runtime_tests':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),'local_only':True}))
    raise SystemExit(not result.wasSuccessful())
