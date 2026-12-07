from contextlib import ExitStack
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest

SCRIPT = '''
import streamlit as st
from pages.avatar_page import show_avatar_page
st.session_state.setdefault('user_id','P1')
st.session_state.setdefault('_authenticated_user_id','P1')
st.session_state.setdefault('current_session_id','s1')
st.session_state.setdefault('review_mode',True)
st.session_state.setdefault('selected_news',dict(news_id='n1',title='記事',summary='概要'))
st.session_state.setdefault('summary_news_id','n1')
st.session_state.setdefault('opinion_candidates',dict(main_issue='争点',gradient_opinions=['候補'+str(i) for i in range(1,8)],alternative_perspectives=[dict(perspective='視点'+str(i),opinion='候補'+str(i)) for i in range(8,11)]))
st.session_state.setdefault('opinion_prediction',dict(predicted_opinion_id='2',predicted_opinion_text='候補2',inferred_tendencies=['本人の判断基準についての仮説'],prediction_reason='非表示の予測理由'))
st.session_state.setdefault('review_result',dict(user_opinion='本人の文章',difference_reason='AIの長い推論'))
st.session_state.setdefault('pending_opinion_response',dict(selected_opinion_id='1',selected_opinion_text='候補1',correction_text=''))
show_avatar_page()
'''


class Step3RadioTests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        self.stack.enter_context(patch('experiment_usage.record_completed_usage'))
        self.stack.enter_context(patch('pages.avatar_page.schema_enabled',return_value=True))
        self.stack.enter_context(patch('correction_jobs.deferred_enabled',return_value=True))
        self.save=self.stack.enter_context(patch('correction_persistence.save_news_correction',return_value='saved-correction'))

    def app(self):
        app=AppTest.from_string(SCRIPT,default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def click_save(self,app):
        next(b for b in app.button if b.label.startswith('この内容で確定して保存する')).click().run()
        self.assertFalse(app.exception)

    def test_unselected_is_not_saved_and_partial_correction_reaches_existing_save(self):
        app=self.app()
        self.assertIsNone(app.radio(key='tendency_rating_n1_0').value)
        self.assertFalse(app.select_slider)
        self.assertFalse(any(c.label=='この評価を選ぶ' for c in app.checkbox))
        self.click_save(app)
        self.save.assert_not_called()
        self.assertTrue(app.warning)
        app.radio(key='tendency_rating_n1_0').set_value('一部合っている').run()
        text=app.text_area(key='tendency_correction_n1_0')
        self.assertEqual(text.label,'どこが違うか、あなたの考えを教えてください')
        self.assertEqual(text.proto.placeholder,'例：〇〇という観点よりも、△△を重視しているため。')
        self.click_save(app)
        self.save.assert_not_called()  # Existing required-correction rule remains.
        app.text_area(key='tendency_correction_n1_0').set_value('本人の訂正・補足\n全文').run()
        app.text_area(key='user_custom_value_n1').set_value('その他の価値観').run()
        self.click_save(app)
        self.save.assert_called_once()
        saved=self.save.call_args.kwargs
        self.assertEqual(saved['feedback_items'],[dict(hypothesis_index=1,ai_hypothesis='本人の判断基準についての仮説',user_rating='一部合っている',user_correction='本人の訂正・補足\n全文')])
        self.assertEqual(saved['user_added'],'その他の価値観')
        self.assertTrue(app.radio(key='tendency_rating_n1_0').disabled)

    def test_all_four_choices_keep_exact_existing_save_values(self):
        for choice in ('合っている','一部合っている','違う','判断できない'):
            self.save.reset_mock()
            app=self.app()
            app.radio(key='tendency_rating_n1_0').set_value(choice).run()
            if choice in ('一部合っている','違う'):
                app.text_area(key='tendency_correction_n1_0').set_value('本人の補足').run()
            self.click_save(app)
            self.save.assert_called_once()
            item=self.save.call_args.kwargs['feedback_items'][0]
            self.assertEqual(item['user_rating'],choice)
            self.assertEqual(item['user_correction'],'本人の補足' if choice in ('一部合っている','違う') else '')


if __name__=='__main__':unittest.main()
