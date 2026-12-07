import unittest
from history_presentation import history_overview, history_details, details_html


class HistoryPresentationTests(unittest.TestCase):
    def row(self, kind='対話訂正'):
        return dict(event_key='internal-key',source_table='app.private_internal',user_id='P1',display_name='名前',kind=kind,
                    event_at='2026-12-01T15:00:00Z',recorded_at_raw='2026-12-01T15:00:00Z',topic='保存したテーマ',
                    before_text='元の発言\n'+ '長い文章' * 500,after_text='訂正後の全文',reason='保存理由',
                    saved_record={'previous_message':'直前の発言','final_type':'style','input_kind':'instruction'},current_record=None)

    def test_overview_has_four_columns_and_no_internal_data(self):
        result=history_overview([self.row()])[0]
        self.assertEqual(list(result),['日時（JST）','ユーザー名・参加者ID','記録の種類','ニュースタイトル・対話テーマ・記録の概要'])
        self.assertEqual(result['日時（JST）'],'2026/12/02 00:00:00')
        self.assertEqual(result['ユーザー名・参加者ID'],'名前（P1）')
        self.assertNotIn('internal-key',str(result))

    def test_details_keep_full_text_wrap_escape_and_no_internal_ids(self):
        row=self.row()
        items=history_details(row,utc=True)
        self.assertEqual(dict(items)['訂正前の発言'],row['before_text'])
        markup=details_html(items+[('テスト','<script>alert("x")</script>')])
        self.assertIn('white-space:pre-wrap',markup)
        self.assertIn('overflow-x:auto',markup)
        self.assertNotIn('<script>',markup)
        self.assertIn('&lt;script&gt;',markup)
        self.assertNotIn('internal-key',markup)
        self.assertNotIn('app.private_internal',markup)
        self.assertEqual(dict(items)['訂正の種類'],'話し方・言葉遣い')

    def test_type_specific_fields_and_absent_values(self):
        news=self.row('ニュース提示')
        news['saved_record']={'提示されたニュース':[{'title':'原題A','news_id':'hidden'},{'title':'原題B'}]}
        items=dict(history_details(news))
        self.assertEqual(history_overview([news])[0]['ニュースタイトル・対話テーマ・記録の概要'],'ニュース2件を提示')
        self.assertEqual(items['提示記事 1'],'原題A')
        self.assertEqual(items['提示記事 2'],'原題B')
        self.assertNotIn('AI予測',items)
        feedback=self.row('価値観フィードバック')
        feedback['saved_record']={'ai_hypothesis':'本人の推定価値観','user_rating':'一部合っている','user_correction':'本人の補足'}
        items=dict(history_details(feedback))
        self.assertEqual(items['本人評価（保存値）'],'一部合っている')
        self.assertEqual(items['訂正・補足'],'本人の補足')
        no_reason=self.row('意見回答・訂正')
        no_reason['reason']=''
        self.assertNotIn('訂正理由・補足（保存値）',dict(history_details(no_reason)))

    def test_current_state_is_separate_from_saved_answer(self):
        row=self.row('意見回答・訂正')
        row['current_record']={'current_fields':{'user_final_opinion':'現在の本人意見'}}
        items=dict(history_details(row))
        self.assertEqual(items['本人回答'],'訂正後の全文')
        self.assertEqual(items['現在有効な本人意見（履歴とは別）'],'現在の本人意見')

    def test_selected_row_renders_two_column_details_without_json(self):
        from streamlit.testing.v1 import AppTest
        app=AppTest.from_string('''
import streamlit as st
from unittest.mock import Mock, patch
from pages.admin_page import render_history
reader=Mock()
reader.history.return_value={"total":1,"page":1,"pages":1,"rows":[{
    "event_key":"hidden-key","user_id":"P1","display_name":"名前","kind":"意見回答・訂正",
    "event_at":"2026-12-01T15:00:00Z","recorded_at_raw":"2026-12-01T15:00:00Z",
    "topic":"原題","before_text":"AIの予測全文","after_text":"本人の回答全文",
    "reason":"本人の理由","source_table":"app.hidden_table","saved_record":{},"current_record":None}]}
with patch("streamlit.dataframe",return_value={"selection":{"rows":[0]}}):
    render_history(reader,"fixture")
''',default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.json)
        body=app.get('html')[0].proto.body
        for text in ('項目名','保存内容','AIの予測全文','本人の回答全文','本人の理由'):
            self.assertIn(text,body)
        self.assertNotIn('hidden-key',body)
        self.assertNotIn('hidden_table',body)

    def test_profile_and_memory_details_omit_internal_fields(self):
        from history_presentation import record_details
        items=dict(record_details({'user_id':'P1','display_name':'名前','raw_row_id':'hidden-id',
                    'profile':{'version':1,'preset_id':'frank'},'metadata':{'original_text':'元の文章','api_key':'hidden-secret'}}))
        self.assertEqual(items['話し方'],'フランク')
        self.assertEqual(items['記憶の関連情報：元の発言'],'元の文章')
        self.assertNotIn('hidden-id',str(items))
        self.assertNotIn('hidden-secret',str(items))


class UsageSummaryTests(unittest.TestCase):
    def test_fixed_order_and_zero_rows(self):
        from history_presentation import usage_summary
        rows=usage_summary({})
        self.assertEqual([r['項目'] for r in rows],['参加者登録・変更回数','ニュース提示回数','ニュース選択回数','ニュース意見訂正数','対話モード訂正数','価値観フィードバック数'])
        self.assertEqual([r['件数'] for r in rows],[0]*6)

    def test_maps_all_value_events_without_other_events(self):
        from history_presentation import usage_summary
        counts={'参加者登録':1,'ニュース提示':75,'ニュース選択':49,'意見回答・訂正':8,'対話訂正':4,
                '価値観フィードバック':21,'価値観推定・評価':2,'追加価値観の登録':3,'共通価値観フィードバック':4,'訂正の変更履歴':99}
        self.assertEqual([r['件数'] for r in usage_summary(counts)],[1,75,49,8,4,30])
        self.assertEqual(usage_summary({'ニュース選択':2})[2]['件数'],2)
