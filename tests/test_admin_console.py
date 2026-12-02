import os
from pathlib import Path
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest


SCRIPT = '''
import streamlit as st
from unittest.mock import patch
from pages.login_page import show_login_page
from participant_auth import show_admin_login_page, render_admin_access
from pages.admin_page import show_admin_page
from access_control import is_admin
st.session_state.setdefault("user_id", None)
render_admin_access()
if is_admin() and st.session_state.get("admin_console"):
    with patch("pages.admin_page.ResearchReader") as reader:
        reader.return_value.dashboard.return_value = ({}, None)
        show_admin_page()
elif st.session_state.get("admin_login_mode"):
    show_admin_login_page()
else:
    show_login_page()
st.session_state["test_admin"] = is_admin()
'''


class AdminConsoleTests(unittest.TestCase):
    def app(self):
        return AppTest.from_string(SCRIPT, default_timeout=30).run()

    def click(self, app, label):
        next(b for b in app.button if b.label == label).click().run()
        self.assertFalse(app.exception)

    def test_login_navigation_failure_success_switch_and_logout_without_participant(self):
        with patch.dict(os.environ, {"ADMIN_ACCESS_CODE": "0000"}):
            app = self.app()
            self.click(app, "管理者モードへ")
            self.assertEqual([t.label for t in app.text_input], ["管理者パスワード"])
            self.assertEqual(app.text_input[0].proto.type, 1)  # TextInput.PASSWORD
            self.assertEqual(app.text_input[0].proto.autocomplete, 'current-password')
            self.assertTrue(app.get('form')[0].proto.form.enter_to_submit)
            app.text_input[0].set_value("wrong").run()
            self.click(app, "管理者としてログイン")
            self.assertFalse(app.session_state["test_admin"])
            self.assertTrue(app.error)
            self.click(app, "通常ログインに戻る")
            self.assertEqual(app.text_input[0].label, "参加者ID")
            self.click(app, "管理者モードへ")
            app.text_input[0].set_value("0000").run()
            self.click(app, "管理者としてログイン")
            self.assertTrue(app.session_state["test_admin"])
            self.assertIsNone(app.session_state["user_id"])
            self.assertNotIn("_authenticated_user_id", app.session_state)
            self.assertTrue(any(h.value == "研究データ管理" for h in app.subheader))
            self.assertEqual(len(app.tabs), 5)
            self.assertNotIn("ユーザーモードへ切り替え", [b.label for b in app.button])
            self.click(app, "管理者ログアウト")
            self.assertFalse(app.session_state["test_admin"])
            self.assertEqual(app.text_input[0].label, "参加者ID")

    def test_management_db_boundary_denies_participants_before_connection(self):
        app = AppTest.from_string('''
import streamlit as st
from unittest.mock import patch
from pages.admin_page import list_research_participants
from access_control import admin_subject, require_owner
st.session_state.update(user_id="P1", _authenticated_user_id="P1")
with patch("research_data.PostgresDatabase", side_effect=AssertionError("must not connect")):
    try:
        list_research_participants()
    except PermissionError:
        st.success("denied")
    try:
        with admin_subject("P2"):
            require_owner("P2", write=True)
    except PermissionError:
        st.success("scope denied")
''', default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.success), 2)

    def test_real_app_routes_to_console_without_participant(self):
        with patch.dict(os.environ, {"ADMIN_ACCESS_CODE": "0000"}), \
             patch("pages.admin_page.ResearchReader") as reader:
            reader.return_value.dashboard.return_value = ({}, None)
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
            self.assertFalse(app.exception)
            self.click(app, "管理者モードへ")
            app.text_input(key="admin_password").set_value("0000").run()
            self.click(app, "管理者としてログイン")
            self.assertIsNone(app.session_state["user_id"])
            self.assertTrue(any(h.value == "研究データ管理" for h in app.subheader))
            self.assertEqual(len(app.tabs), 5)
            self.assertNotIn("表示モード", [r.label for r in app.radio])
            self.click(app, "管理者ログアウト")
            self.assertNotIn("_admin_authenticated", app.session_state)

    def test_admin_scope_is_explicit_and_cleared_after_logout(self):
        app = AppTest.from_string('''
import streamlit as st
from access_control import admin_subject, require_owner
from participant_auth import logout_admin
st.session_state._admin_authenticated = True
with admin_subject("P2"):
    require_owner("P2", write=True)
    st.success("allowed")
try:
    require_owner("P2", write=True)
except PermissionError:
    st.success("scope ended")
logout_admin()
try:
    with admin_subject("P2"):
        pass
except PermissionError:
    st.success("logged out")
''', default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.success), 3)
