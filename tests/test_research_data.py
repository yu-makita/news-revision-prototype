import csv
from datetime import date, datetime, timezone
import io
import json
import unittest
from unittest.mock import Mock, MagicMock, patch
from streamlit.testing.v1 import AppTest
from research_data import ResearchReader, clean, csv_bytes, display_rows


class ResearchDataTests(unittest.TestCase):
    def reader(self):
        database = MagicMock()
        reader = ResearchReader(database)
        reader._catalog = {'app.participants': {'user_id': 'text', 'display_name': 'text', 'created_at': 'text'},
                           'app.news_opinion_records': {'correction_id': 'text', 'user_id': 'text', 'created_at': 'text'}}
        conn = database.connection.return_value.__enter__.return_value
        return reader, conn

    def test_filters_parameterized_pagination_and_readonly(self):
        reader, conn = self.reader()
        conn.execute.return_value.fetchone.return_value = (51,)
        conn.execute.return_value.fetchall.return_value = [('id', 'P1', '2026-12-01T00:00:00Z')]
        result = reader.page('app.news_opinion_records', user_id="P1' OR true --", start=date(2026,12,1), end=date(2026,12,1), page=2, size=25)
        self.assertEqual(result['total'], 51)
        self.assertEqual(result['page'], 2)
        self.assertEqual(result['rows'][0]['user_id'], 'P1')
        calls = conn.execute.call_args_list
        self.assertIn('SET TRANSACTION READ ONLY', [c.args[0] for c in calls if isinstance(c.args[0], str)])
        query, params = calls[-1].args
        self.assertNotIn("P1' OR true", query.as_string())
        self.assertIn('DESC NULLS LAST', query.as_string())
        self.assertEqual(params[0], "P1' OR true --")
        self.assertEqual(params[-2:], [25,25])
        self.assertEqual(params[1].isoformat(), '2026-12-01T00:00:00+09:00')
        self.assertEqual(params[2].isoformat(), '2026-12-02T00:00:00+09:00')

    def test_unknown_tables_columns_and_unbounded_requests_rejected(self):
        reader, conn = self.reader()
        for table in ('private.participant_credentials', 'auth.users', 'app.participants; DROP TABLE app.participants'):
            with self.assertRaises(ValueError):
                reader.page(table)
        with self.assertRaises(ValueError):
            reader.page('app.participants', size=100000)
        with self.assertRaises(ValueError):
            reader.page('app.participants', extra={'password': 'x'})
        conn.execute.assert_not_called()

    def test_csv_unicode_json_redaction_and_formula_safety(self):
        data = [{'name':'田中', 'text':'=1+1', 'metadata':{'detail':['保存値'], 'api_key':'private-value'},
                 'sync_error':'postgres://password@example.invalid/db', 'url':'https://x.invalid?api_key=hidden'}]
        encoded = csv_bytes(data)
        self.assertTrue(encoded.startswith(b'\xef\xbb\xbf'))
        row = next(csv.DictReader(io.StringIO(encoded.decode('utf-8-sig'))))
        self.assertEqual(row['name'], '田中')
        self.assertEqual(row['text'], "'=1+1")
        self.assertEqual(json.loads(row['metadata'])['detail'], ['保存値'])
        for forbidden in ('private-value', 'password@example', '=hidden'):
            self.assertNotIn(forbidden, encoded.decode('utf-8-sig'))
        self.assertEqual(clean('{"password":"hidden"}')['password'], '[非表示]')

    def test_jst_utc_raw_and_invalid_timestamps(self):
        rows = display_rows([{'created_at':'2026-11-30T15:00:00Z', 'updated_at':'not-a-date'}], utc=True)
        self.assertEqual(rows[0]['created_at (JST)'], '2026-12-01 00:00:00+09:00')
        self.assertEqual(rows[0]['created_at (保存値)'], '2026-11-30T15:00:00Z')
        self.assertEqual(rows[0]['updated_at'], 'not-a-date')

    def test_latest_record_checks_update_and_creation_times(self):
        reader, conn = self.reader()
        reader._catalog = {'app.participants': {'user_id':'text','created_at':'text','updated_at':'text'}}
        conn.execute.return_value.fetchone.side_effect = [(2,), (datetime(2026,12,1,tzinfo=timezone.utc),)]
        counts, latest = reader.dashboard()
        self.assertEqual(counts['登録参加者数'], 2)
        self.assertEqual(latest.day, 1)
        query = conn.execute.call_args.args[0].as_string()
        self.assertIn('greatest(', query)
        self.assertIn('"updated_at"', query)

    def test_every_read_boundary_denies_nonadmin_even_with_cached_catalog(self):
        app = AppTest.from_string('''
import streamlit as st
from unittest.mock import Mock
from research_data import ResearchReader
st.session_state.update(user_id="P1", _authenticated_user_id="P1")
r = ResearchReader(Mock())
r._catalog = {"app.participants": {"user_id":"text"}}
operations = [lambda:r.page("app.participants"), r.catalog, r.participants, r.dashboard, r.job_counts, r.history, lambda:r.history_counts("P1"), lambda:r.experiment_usage("P1")]
for op in operations:
    try:
        op()
    except PermissionError:
        st.success("denied")
r.database.connection.assert_not_called()
''', default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.success), 8)

    def test_five_lazy_tabs_and_user_switch_refresh(self):
        app = AppTest.from_string('''
import streamlit as st
from unittest.mock import patch
from pages.admin_page import show_admin_page
from research_data import ResearchReader
class Fixture(ResearchReader):
    def __init__(self):
        self._catalog = {"app.participants":{"user_id":"text"}, "app.speech_style_profiles":{"user_id":"text"},
            "app.correction_evidence":{"user_id":"text","source_type":"text","final_type":"text"},
            "private.correction_jobs":{"user_id":"text","status":"text","created_at":"timestamp with time zone"}}
    def dashboard(self, zone='UTC'): return {"登録参加者数":2}, None
    def participants(self, search='', page=1): return [{"user_id":"P1","display_name":"一郎"},{"user_id":"P2","display_name":"二郎"}]
    def job_counts(self): return {"private.correction_jobs":{"pending":1,"succeeded":2}}
    def experiment_usage(self, user_id): return {'news_usage':2,'dialogue_usage':3,'dialogue_corrections':1,'imported_evaluations':0,'registered_imports':0}
    def history_counts(self, user_id, naive_zone='UTC'): return {"対話訂正":1}
    def history(self, **kw):
        return {"total":1,"page":1,"pages":1,"rows":[{"event_key":"e1","user_id":kw.get("user_id") or "P1",
            "display_name":"一郎","event_at":"2026-12-01T00:00:00Z","recorded_at_raw":"2026-12-01T00:00:00Z",
            "kind":"対話訂正","topic":"保存済みテーマ","before_text":"全文の訂正前","after_text":"全文の訂正後",
            "reason":"保存した理由","source_table":"app.correction_evidence","saved_record":{},"current_record":None}]}
    def page(self, table, **kw):
        st.session_state["last_query"] = [table, kw.get("user_id")]
        return {"total":1,"page":1,"pages":1,"rows":[{"user_id":kw.get("user_id") or "P1", "text":"保存済み発言"}]}
st.session_state._admin_authenticated = True
if st.session_state.get('test_tab'):
    st.session_state.admin_tabs = st.session_state.test_tab
with patch("pages.admin_page.ResearchReader", Fixture): show_admin_page()
''', default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.tabs),5)
        self.assertEqual([tab.label for tab in app.tabs], ['① ダッシュボード','② 全ユーザーの履歴','③ ユーザー別記録','④ 全データ・CSV出力','⑤ 同期ジョブ'])
        self.assertEqual(len(app.dataframe),0)  # Inactive tabs never fetch rows.
        for label in ('② 全ユーザーの履歴','③ ユーザー別記録','④ 全データ・CSV出力','⑤ 同期ジョブ'):
            app.session_state['test_tab'] = label
            app.run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            if label == '② 全ユーザーの履歴':
                self.assertEqual(list(app.dataframe[0].value.columns), ['日時（JST）','ユーザー名・参加者ID','記録の種類','ニュースタイトル・対話テーマ・記録の概要'])
                self.assertIn('対話訂正', app.dataframe[0].value['記録の種類'].tolist())
                self.assertFalse(any(e.label=='全文・関連情報を開く' for e in app.expander))
                self.assertFalse(app.json)
            else:
                self.assertTrue(app.dataframe)
        app.session_state['test_tab'] = '③ ユーザー別記録'
        app.run()
        app.selectbox(key='admin_participant').set_value('P2').run()
        self.assertEqual(app.session_state['last_query'][1], 'P2')
        history = next(d.value for d in app.dataframe if 'ユーザー名・参加者ID' in d.value.columns)
        self.assertTrue(all('（P2）' in value for value in history['ユーザー名・参加者ID']))
        app.session_state['test_tab'] = '④ 全データ・CSV出力'
        app.run()
        app.selectbox(key='admin_export_table').set_value('app.correction_evidence').run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['last_query'][0], 'app.correction_evidence')
        self.assertTrue(app.get('download_button'))
