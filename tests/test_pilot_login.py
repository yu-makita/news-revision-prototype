import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest


SCRIPT = '''
import streamlit as st
from unittest.mock import patch
from access_control import actor, is_admin
from pages.login_page import show_login_page

def exists(uid):
    assert uid
    st.session_state.setdefault("lookup_calls", []).append(uid)
    return uid == "P0001"

if actor() is None:
    st.session_state.setdefault("_admin_user_id", "P0002")
    st.session_state.setdefault("old_draft", "previous participant")
    with patch("pages.login_page.user_exists", side_effect=exists):
        show_login_page()
else:
    st.session_state["logged_in_id"] = actor()
    st.session_state["admin_after_login"] = is_admin()
'''


class PilotLoginTests(unittest.TestCase):
    def app(self):
        app = AppTest.from_string(SCRIPT, default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def test_login_form_has_only_id_and_login_with_pilot_notice(self):
        app = self.app()
        self.assertEqual([t.label for t in app.text_input], ["参加者ID"])
        self.assertEqual([b.label for b in app.main.button], ["ログイン", "新規登録", "参加者IDをお忘れの場合", "管理者モードへ"])
        self.assertEqual([b.proto.type for b in app.main.button], ["primary", "secondary", "tertiary", "tertiary"])
        self.assertEqual([b.label for b in app.sidebar.button], [])
        self.assertTrue(any("本人確認なし" in c.value and "本番公開" in c.value for c in app.caption))

    def test_native_enter_submits_the_same_login_form(self):
        app = self.app()
        form = app.get("form")[0].proto.form
        self.assertEqual(form.form_id, "participant_login_form")
        self.assertTrue(form.enter_to_submit)
        self.assertEqual(app.text_input[0].proto.form_id, form.form_id)
        self.assertEqual(app.text_input[0].key, "participant_login_id")
        self.assertEqual(app.text_input[0].proto.autocomplete, "off")
        self.assertEqual(app.main.button[0].proto.form_id, form.form_id)
        self.assertTrue(app.main.button[0].proto.is_form_submitter)
        # Registration/admin navigation must not submit the participant form.
        self.assertFalse(app.main.button[1].proto.form_id)
        self.assertFalse(app.main.button[2].proto.form_id)
        self.assertFalse(app.main.button[3].proto.form_id)

    def test_existing_id_login_normalizes_id_without_granting_admin(self):
        app = self.app()
        app.text_input[0].set_value(" p0001 ").run()
        app.main.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["logged_in_id"], "P0001")
        self.assertFalse(app.session_state["admin_after_login"])
        self.assertNotIn("old_draft", app.session_state)
        self.assertNotIn("_admin_user_id", app.session_state)

    def test_empty_and_unknown_ids_do_not_create_a_session(self):
        for value in ("", "   ", "\t　 ", "P9999"):
            app = self.app()
            app.text_input[0].set_value(value).run()
            app.main.button[0].click().run()
            self.assertFalse(app.exception)
            self.assertTrue(app.error)
            self.assertNotIn("_authenticated_user_id", app.session_state)
            self.assertEqual(app.session_state["lookup_calls"] if "lookup_calls" in app.session_state else [],
                             ["P9999"] if value == "P9999" else [])

    def test_registration_navigation_remains_available(self):
        app = self.app()
        next(b for b in app.main.button if b.label == "新規登録").click().run()
        self.assertTrue(app.session_state["register_mode"])

    def test_admin_navigation_does_not_submit_participant_id(self):
        app = self.app()
        app.text_input[0].set_value("P9999")
        next(b for b in app.main.button if b.label == "管理者モードへ").click().run()
        self.assertTrue(app.session_state["admin_login_mode"])
        self.assertFalse(app.error)
        self.assertNotIn("lookup_calls", app.session_state)

    def test_recovery_navigation_does_not_submit_login(self):
        app = self.app()
        app.text_input[0].set_value("P9999")
        next(b for b in app.main.button if b.label == "参加者IDをお忘れの場合").click().run()
        self.assertTrue(app.session_state["participant_id_recovery_mode"])
        self.assertNotIn("lookup_calls", app.session_state)
        self.assertNotIn("_authenticated_user_id", app.session_state)

    def test_id_lookup_needs_no_credential_or_profile_read(self):
        import database
        from postgres_storage import PostgresDatabase
        backend = PostgresDatabase()
        conn = Mock()
        with patch.object(backend, "connection") as lease, patch.object(database, "get_spreadsheet", return_value=backend):
            lease.return_value.__enter__.return_value = conn
            conn.execute.return_value.fetchone.return_value = (1,)
            self.assertTrue(database.user_exists(" p0001 "))
            conn.execute.assert_called_once_with("SELECT 1 FROM app.participants WHERE user_id=%s", ("P0001",))
            conn.execute.return_value.fetchone.return_value = None
            self.assertFalse(database.user_exists("P9999"))


if __name__ == "__main__":
    unittest.main()
