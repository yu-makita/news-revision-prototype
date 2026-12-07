import json
import unittest
from contextlib import nullcontext
from copy import deepcopy
from unittest.mock import patch, MagicMock
from streamlit.testing.v1 import AppTest
from test_experiment_ui import SCRIPT
from test_opinion_structure import axis_data
from experiment_protocol import generate_reason_candidates, validate_item, predict_news


class NewsReasonTests(unittest.TestCase):
    def test_generation_inputs_and_validation(self):
        with patch('llm.call_llm', return_value=json.dumps({'reasons':['費用を抑えたい','便利に使いたい','安全性を重視したい']})) as call:
            self.assertEqual(len(generate_reason_candidates({'title':'対象記事','summary':'記事概要','prediction':'SECRET'},'選んだ意見')),3)
            prompt=call.call_args.args[0]
            self.assertIn('選んだ意見',prompt)
            self.assertNotIn('SECRET',prompt)
            self.assertEqual(call.call_args.kwargs['thinking_level'],'low')
        for response in ('{}','bad','{"reasons":["a"]}','{"reasons":["a","a","b"]}'):
            with self.subTest(response=response),patch('llm.call_llm',return_value=response),self.assertRaises(ValueError):
                generate_reason_candidates({'title':'記事'},'意見')

    def app(self):
        script=SCRIPT.replace("show_experiment_page()", "with patch('experiment_protocol.generate_reason_candidates',return_value=['費用を抑えたい','便利に使いたい','安全性を重視したい']):\n        show_experiment_page()")
        return AppTest.from_string(script,default_timeout=30).run()

    def test_multiple_other_and_durable_resume(self):
        app=self.app()
        next(b for b in app.button if b.label=='この意見を選ぶ').click().run()
        self.assertFalse(any(w.label=='該当しない場合の意見' for w in app.text_area))
        next(b for b in app.button if b.label=='判断理由の候補を作る').click().run()
        app.multiselect[0].set_value(['費用を抑えたい','安全性を重視したい','その他']).run()
        next(w for w in app.text_area if w.label=='その他の判断理由（任意）').set_value('自分の補足').run()
        saved=deepcopy(app.session_state['saved_items'])
        self.assertNotIn('actual',saved[('news',1)]['data'])
        self.assertFalse(any(b.label=='AIの予測を生成・表示' for b in app.button))
        # A new session receives only durable records, no old widget state.
        resumed=AppTest.from_string(SCRIPT.replace("show_experiment_page()", "with patch('experiment_protocol.generate_reason_candidates',return_value=[]):\n        show_experiment_page()"),default_timeout=30)
        resumed.session_state.initialized=True
        resumed.session_state.saved_items=saved
        # Opinion selector is session-local; restore the persisted draft on render.
        resumed.run()
        self.assertFalse(resumed.exception)
        next(b for b in resumed.button if b.label=='本人回答を確定').click().run()
        actual=resumed.session_state['saved_items'][('news',1)]['data']['actual']
        self.assertEqual(actual['selected_reasons'],['費用を抑えたい','安全性を重視したい'])
        self.assertEqual(actual['other_reason'],'自分の補足')
        self.assertEqual(len(actual['reason_candidates']),3)

    def test_optional_reason_and_no_prediction_leak(self):
        data={'news':{'title':'記事'},'candidates':axis_data(),'conditions':{'learning':False}}
        store=MagicMock();run={'user_id':'P1','experiment_id':'e'}
        item={'data':data,'checkpoint':'T0','slot':1}
        with self.assertRaises(ValueError): predict_news(store,run,item)
        data['actual']={'opinion_id':'1','opinion_text':__import__('opinion_structure').opinion_options(axis_data())['1'],'reason':''}
        validate_item('news',1,data)
        prediction={'predicted_opinion_id':'1','predicted_opinion_text':data['actual']['opinion_text'],'prediction_reason':'予測理由'}
        with patch('evaluation_context.evaluation_run',return_value=nullcontext()),patch('opinion_generator.predict_user_opinion',return_value=prediction) as call:
            predict_news(store,run,item)
            self.assertEqual(call.call_args.args,('P1',data['news'],data['candidates']))
        data.update(prediction=prediction,reason_score=4)
        validate_item('news',1,data,True)

    def test_optional_ui(self):
        app=self.app()
        next(b for b in app.button if b.label=='この意見を選ぶ').click().run()
        next(b for b in app.button if b.label=='本人回答を確定').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['saved_items'][('news',1)]['data']['actual']['reason'],'')
        self.assertIn('AIの予測を生成・表示',[b.label for b in app.button])
        items=deepcopy(app.session_state['saved_items'])
        actual=items[('news',1)]['data']['actual']
        items[('news',1)]['data']['prediction']={'predicted_opinion_id':actual['opinion_id'],
            'predicted_opinion_text':actual['opinion_text'],'prediction_reason':'AIの判断理由'}
        app.session_state.saved_items=items
        app.run()
        next(w for w in app.selectbox if w.label=='判断理由の一致度（1〜5）').set_value('評価不可').run()
        next(b for b in app.button if b.label=='ニュース評価を保存').click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.session_state['saved_items'][('news',1)]['completed'])
        self.assertIsNone(app.session_state['saved_items'][('news',1)]['data']['reason_score'])

    def test_none_only_custom_and_changed_answer_clears_reasons(self):
        app=self.app()
        next(b for b in app.button if b.label=='該当する意見がない').click().run()
        self.assertTrue(any(w.label=='該当しない場合の意見' for w in app.text_area))
        next(w for w in app.text_area if w.label=='該当しない場合の意見').set_value('自分の意見').run()
        next(b for b in app.button if b.label=='判断理由の候補を作る').click().run()
        app.multiselect[0].set_value(['費用を抑えたい']).run()
        next(b for b in app.button if b.label=='この意見を選ぶ').click().run()
        self.assertFalse(any(w.label=='該当しない場合の意見' for w in app.text_area))
        self.assertFalse([w for w in app.multiselect if w.label=='あなたの判断理由（任意・複数選択可）'])
        next(b for b in app.button if b.label=='本人回答を確定').click().run()
        self.assertEqual(app.session_state['saved_items'][('news',1)]['data']['actual']['reason'],'')

    def test_free_reason_is_primary_and_survives_assistance(self):
        app=self.app()
        self.assertTrue(any(w.label=='あなたの判断理由（任意）' for w in app.text_area))
        self.assertFalse([w for w in app.multiselect if w.label=='あなたの判断理由（任意・複数選択可）'])
        next(w for w in app.text_area if w.label=='あなたの判断理由（任意）').set_value('自分で考えた理由').run()
        next(b for b in app.button if b.label=='この意見を選ぶ').click().run()
        next(b for b in app.button if b.label=='判断理由の候補を作る').click().run()
        self.assertEqual(next(w for w in app.text_area if w.label=='あなたの判断理由（任意）').value,'自分で考えた理由')
        app.multiselect[0].set_value(['費用を抑えたい']).run()
        saved=deepcopy(app.session_state['saved_items'])
        resumed=AppTest.from_string(SCRIPT,default_timeout=30)
        resumed.session_state.initialized=True
        resumed.session_state.saved_items=saved
        resumed.run()
        self.assertEqual(next(w for w in resumed.text_area if w.label=='あなたの判断理由（任意）').value,'自分で考えた理由')
        next(b for b in resumed.button if b.label=='本人回答を確定').click().run()
        actual=resumed.session_state['saved_items'][('news',1)]['data']['actual']
        self.assertEqual(actual['free_reason'],'自分で考えた理由')
        self.assertEqual(actual['reason'],'自分で考えた理由\n費用を抑えたい')
        self.assertEqual(actual['selected_reasons'],['費用を抑えたい'])

    def test_free_reason_without_assistance(self):
        app=self.app()
        next(b for b in app.button if b.label=='この意見を選ぶ').click().run()
        next(w for w in app.text_area if w.label=='あなたの判断理由（任意）').set_value('自由記述のみ').run()
        next(b for b in app.button if b.label=='本人回答を確定').click().run()
        actual=app.session_state['saved_items'][('news',1)]['data']['actual']
        self.assertEqual(actual['reason'],'自由記述のみ')
        self.assertEqual(actual['reason_candidates'],[])
