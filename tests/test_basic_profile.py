import os
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from basic_profile import partner_label, background_text


class BasicProfileTests(unittest.TestCase):
    def test_partner_labels_handle_optional_fields_and_duplicate_names(self):
        profile = {"display_name": "田中 太郎", "age": 32, "affiliation": "製造部", "position": "主任"}
        self.assertEqual(partner_label("P0002", profile), "田中 太郎｜32歳｜製造部 主任（P0002）")
        self.assertEqual(partner_label("P0003", {"display_name": "佐藤 花子", "age": 26, "position": "大学院生"}), "佐藤 花子｜26歳｜大学院生（P0003）")
        self.assertEqual(partner_label("P0004", {}), "P0004")
        self.assertEqual(partner_label("P0004", {"age": ""}), "P0004")
        self.assertNotEqual(partner_label("P0002", profile), partner_label("P0003", profile))
        long = partner_label("P0002", dict(profile, display_name="長い名前" * 20, affiliation="長い所属" * 40))
        self.assertLess(len(long), 100)
        self.assertTrue(long.endswith("（P0002）"))

    def test_form_has_optional_empty_age_and_all_basic_fields(self):
        script = '''
import streamlit as st
from user_form import show_user_registration_form
st.session_state["profile"] = show_user_registration_form()
'''
        app = AppTest.from_string(script, default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertIsNone(app.number_input(key="basic_profile_new_age").value)
        app.text_input(key="basic_profile_new_display_name").set_value("田中 太郎").run()
        app.number_input(key="basic_profile_new_age").set_value(32).run()
        app.text_input(key="basic_profile_new_affiliation").set_value("製造部").run()
        app.text_input(key="basic_profile_new_position").set_value("主任").run()
        profile = app.session_state["profile"]
        self.assertEqual((profile["display_name"], profile["age"], profile["affiliation"], profile["position"]), ("田中 太郎", 32, "製造部", "主任"))
        self.assertIn("big5", profile)
        self.assertEqual(profile["speech_style_id"], "neutral")

    def test_registration_text_fields_disable_browser_autocomplete_with_distinct_keys(self):
        app = AppTest.from_string('''
from user_form import show_user_registration_form
show_user_registration_form()
''', default_timeout=30).run()
        self.assertFalse(app.exception)
        for key in ("basic_profile_new_display_name", "basic_profile_new_affiliation", "basic_profile_new_position"):
            self.assertEqual(app.text_input(key=key).proto.autocomplete, "off")
        next(s for s in app.selectbox if s.label == "職業（任意）").select("その他").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.text_input(key="registration_occupation_text").proto.autocomplete, "off")
        keys = [w.key for w in app.text_input]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertNotIn("participant_login_id", keys)

    def test_registration_requires_display_name_before_saving(self):
        app = AppTest.from_string('''
import streamlit as st
from unittest.mock import patch
from pages.register_page import show_register_page
def unexpected(*args, **kwargs):
    raise AssertionError("empty display name must not save")
with patch("pages.register_page.register_user", side_effect=unexpected):
    show_register_page()
''', default_timeout=30).run()
        next(b for b in app.button if b.label == "登録する").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("氏名・表示名" in e.value for e in app.error))

    def test_background_distinguishes_attributes_from_experience(self):
        text = background_text({"affiliation": "製造部", "position": "主任"})
        self.assertIn("所属・部署：製造部", text)
        self.assertIn("経験していない業務や専門知識を補わない", text)
        self.assertIn("価値観・判断基準を決めつけず", text)


ADMIN_SCRIPT = '''
import os
from unittest.mock import patch
import streamlit as st
from participant_auth import render_admin_access
from participant_ui import render_mode_switch
from access_control import is_admin
st.session_state.setdefault("user_id", "P1")
st.session_state.setdefault("_authenticated_user_id", "P1")
with patch.dict(os.environ, {"ADMIN_ACCESS_CODE": "0000"}):
    render_admin_access()
render_mode_switch()
st.text_area("意見の入力", key="review_test_draft")
st.session_state["admin_result"] = is_admin()
'''


class AdminEntryTests(unittest.TestCase):
    def test_default_participant_view_has_no_admin_login(self):
        app = AppTest.from_string(ADMIN_SCRIPT).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.session_state["admin_result"])
        self.assertEqual([e.label for e in app.expander], ["開発者モードを使う"])
        self.assertFalse(app.radio)
        self.assertNotIn("管理者ログイン", [e.label for e in app.expander])

    def test_separate_admin_url_accepts_configured_code_and_retains_drafts(self):
        app = AppTest.from_string(ADMIN_SCRIPT).run()
        app.text_area(key="review_test_draft").set_value("途中の意見").run()
        app.query_params["admin"] = "1"
        app.run()
        app.text_input(key="admin_access_code").set_value("wrong").run()
        next(b for b in app.button if b.label == "管理者として認証").click().run()
        self.assertFalse(app.session_state["admin_result"])
        app.text_input(key="admin_access_code").set_value("0000").run()
        next(b for b in app.button if b.label == "管理者として認証").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.session_state["admin_result"])
        self.assertNotIn("admin", app.query_params)
        for mode in ("開発者", "ユーザー", "開発者"):
            app.radio(key="ui_mode").set_value(mode).run()
            self.assertTrue(app.session_state["admin_result"])
            self.assertEqual(app.text_area(key="review_test_draft").value, "途中の意見")
            self.assertFalse(app.text_input)

    def test_public_configuration_accepts_pilot_admin_without_registration_code(self):
        from runtime_settings import validate_public_configuration
        values = {"APP_ENV": "public", "ADMIN_ACCESS_CODE": "0000",
                  "RAG_BACKEND": "pgvector", "VALUE_SCHEMA_V2_ENABLED": "1", "CORRECTION_DEFERRED_SYNC_ENABLED": "1", "LLM_PROVIDER": "groq"}
        def configuration(key, default=None):
            self.assertNotEqual(key, "REGISTRATION_INVITE_CODE")
            return values.get(key, default)
        with patch("runtime_settings.setting", side_effect=configuration), \
             patch("migration_tools.postgres.connection_settings", return_value={"port": "5432"}), \
             patch("migration_tools.postgres.validate_connection_settings"):
            validate_public_configuration()


if __name__ == "__main__":
    unittest.main()
