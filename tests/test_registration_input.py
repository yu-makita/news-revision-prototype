import unittest
from streamlit.testing.v1 import AppTest

FIELDS = ('extraversion','agreeableness','conscientiousness','emotionality','creativity')
LABELS = ('外向性（任意）','協調性（任意）','勤勉性（任意）','情動性（任意）','創造性（任意）')

SCRIPT = '''
import streamlit as st
from unittest.mock import patch
from pages.register_page import show_register_page
def register(profile, request_id):
    st.session_state.saved_profile = profile
    return 'P0001'
if 'saved_profile' not in st.session_state:
    with patch('pages.register_page.register_user',side_effect=register),patch('pages.register_page.sign_in'):
        show_register_page()
'''


class RegistrationInputTests(unittest.TestCase):
    def app(self):
        app=AppTest.from_string(SCRIPT,default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def submit(self,app):
        next(b for b in app.button if b.label=='登録する').click().run()
        self.assertFalse(app.exception)
        return app.session_state['saved_profile']

    def test_native_numeric_fields_defaults_bounds_and_deferred_blur_commits(self):
        app=self.app()
        for field,label in zip(FIELDS,LABELS):
            widget=app.number_input(key='registration_big5_'+field)
            self.assertEqual(widget.label,label)
            self.assertEqual(widget.value,50)
            self.assertEqual((widget.proto.min,widget.proto.max,widget.proto.step),(0,100,1))
            self.assertTrue(widget.proto.ignore_rerun)
        self.assertFalse(any(s.label in LABELS for s in app.selectbox))
        self.assertTrue(app.text_input(key='basic_profile_new_display_name').proto.ignore_rerun)
        self.assertTrue(app.number_input(key='basic_profile_new_age').proto.ignore_rerun)
        for heading in app.subheader:
            self.assertTrue(heading.proto.hide_anchor)
        self.assertEqual(len(app.subheader),3)
        # Supplementary navigation follows the registration controls in DOM order.
        self.assertEqual(app.button[-1].label,'← ログイン画面に戻る')

    def test_optional_fields_are_visible_without_expander_and_labels_match_requirements(self):
        app=self.app()
        self.assertFalse(app.expander)
        self.assertEqual([s.label for s in app.selectbox],['性別（任意）','職業（任意）','居住地（任意）'])
        self.assertEqual([s.label for s in app.multiselect],['興味のある分野（任意）'])
        self.assertEqual([w.label for w in app.text_input],
                         ['氏名・表示名（必須）','所属・部署（任意）','役職・立場（任意）'])
        self.assertTrue(all(w.label.endswith('（任意）') for w in app.number_input))
        self.assertIn('（必須）',app.subheader[-1].value)
        # Actual choices remain standard keyboard-operable buttons.
        self.assertEqual(len([b for b in app.button if b.key and b.key.startswith('speech_card_')]),6)
        next(s for s in app.selectbox if s.label=='職業（任意）').select('その他').run()
        self.assertFalse(app.exception)
        self.assertEqual(app.text_input(key='registration_occupation_text').label,'職業を入力してください（任意）')

    def test_untouched_fifty_is_passed_to_existing_registration_save(self):
        app=self.app()
        app.text_input(key='basic_profile_new_display_name').set_value('初期値確認')
        saved=self.submit(app)
        self.assertEqual(saved['big5'],dict.fromkeys(FIELDS,50))
        self.assertTrue(all(type(v) is int for v in saved['big5'].values()))
        self.assertEqual((saved['gender'],saved['occupation'],saved['prefecture'],saved['interests']),
                         ('未選択','未選択','未選択',[]))
        self.assertEqual((saved['age'],saved['affiliation'],saved['position']),(None,'',''))
        self.assertEqual(saved['speech_style_id'],'neutral')

    def test_changed_values_survive_other_widget_reruns_without_enter(self):
        app=self.app()
        app.text_input(key='basic_profile_new_display_name').set_value('入力確認')
        values=(0,100,63,48,71)
        for field,value in zip(FIELDS,values):
            app.number_input(key='registration_big5_'+field).set_value(value)
        # A different control submits pending widget state; no Enter is used.
        app.button(key='speech_card_registration_speech_style_frank').click().run()
        self.assertFalse(app.exception)
        app.run()
        self.assertFalse(app.exception)
        for field,value in zip(FIELDS,values):
            self.assertEqual(app.number_input(key='registration_big5_'+field).value,value)
        saved=self.submit(app)
        self.assertEqual(saved['big5'],dict(zip(FIELDS,values)))
        self.assertEqual(saved['speech_style_id'],'frank')

    def test_cleared_score_preserves_existing_unanswered_none_semantics(self):
        app=self.app()
        app.text_input(key='basic_profile_new_display_name').set_value('未回答確認')
        app.number_input(key='registration_big5_extraversion').set_value(None)
        saved=self.submit(app)
        self.assertIsNone(saved['big5']['extraversion'])
        self.assertEqual(saved['big5']['creativity'],50)


if __name__=='__main__':unittest.main()
