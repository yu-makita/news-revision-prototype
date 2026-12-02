import os
from pathlib import Path
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest


class NewsModeAccessTests(unittest.TestCase):
    def test_admin_can_return_to_news_switch_modes_and_revisit_console_with_drafts(self):
        import streamlit as st
        def home():
            st.text_area('回答の下書き',key='review_probe')
        with patch.dict(os.environ,{'ADMIN_ACCESS_CODE':'0000'}), \
             patch('pages.admin_page.ResearchReader') as reader, \
             patch('pages.login_page.user_exists',return_value=True), \
             patch('pages.home_page.show_home_page',side_effect=home), \
             patch('pages.value_review.render_common_value_review'), \
             patch('pages.value_review.render_deferred_status'), \
             patch('pages.correction_ui.render_correction_editor'):
            reader.return_value.dashboard.return_value=({},None)
            app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'app.py'),default_timeout=30).run()
            def click(label):
                next(b for b in app.button if b.label==label).click().run()
                self.assertFalse(app.exception)
            click('管理者モードへ')
            app.text_input(key='admin_password').set_value('0000').run()
            click('管理者としてログイン')
            self.assertFalse(app.radio)
            click('ニュース推薦の動作確認へ')
            self.assertTrue(app.radio(key='ui_mode'))
            next(t for t in app.text_input if t.label=='参加者ID').set_value('P1').run()
            click('ログイン')
            app.session_state['app_mode']='news'
            app.run()
            app.text_area(key='review_probe').set_value('途中の回答').run()
            for mode in ('開発者','ユーザー','開発者'):
                app.radio(key='ui_mode').set_value(mode).run()
                self.assertEqual(app.text_area(key='review_probe').value,'途中の回答')
            click('研究データ管理')
            self.assertFalse(app.radio)
            click('ニュース推薦の動作確認へ')
            self.assertEqual(app.radio(key='ui_mode').value,'開発者')
            self.assertEqual(app.text_area(key='review_probe').value,'途中の回答')

    def test_recommendation_is_identified_by_id_and_not_automatically_selected(self):
        app=AppTest.from_string('''
import streamlit as st
from participant_ui import render_news_list
news=[{"news_id":"one","title":"最初の記事","category":"社会"},{"news_id":"two","title":"おすすめ記事","category":"科学"}]
render_news_list(news,news[1],lambda *args: st.session_state.update(confirmed=True))
''',default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.info)
        self.assertNotIn('AIのおすすめ',app.button(key='participant_news_one_0').label)
        self.assertIn('AIのおすすめ',app.button(key='participant_news_two_1').label)
        self.assertNotIn('confirmed',app.session_state)
        app.button(key='participant_news_one_0').click().run()
        self.assertEqual(app.session_state['participant_news_preview'],'one')
        self.assertNotIn('confirmed',app.session_state)
        self.assertTrue(any('background-color:#FDE68A!important' in m.value for m in app.markdown))
