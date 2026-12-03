from contextlib import ExitStack
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


class RegistrationCompletionTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("runtime_settings.bootstrap_streamlit", "runtime_settings.validate_public_configuration",
                     "participant_auth.render_admin_access", "participant_ui.render_mode_switch"):
            self.stack.enter_context(patch(name))
        self.learning = self.stack.enter_context(patch("pages.value_review.render_common_value_review"))
        self.register = self.stack.enter_context(patch("pages.register_page.register_user", return_value="P0427"))
        self.stack.enter_context(patch("pages.login_page.user_exists", return_value=True))

    def app(self, registering=True):
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30)
        app.session_state["register_mode"] = registering
        return app.run()

    def click(self, app, label):
        next(button for button in app.button if button.label == label).click().run()
        self.assertFalse(app.exception)

    def submit_registration(self, app):
        app.text_input(key="basic_profile_new_display_name").set_value("新規参加者").run()
        self.click(app, "登録する")

    def test_success_waits_for_start_and_rerun_does_not_register_again(self):
        app = self.app()
        self.submit_registration(app)
        self.assertTrue(any(s.value == "登録が完了しました。" for s in app.success))
        self.assertTrue(any('## あなたの参加者IDは **「P0427」** です。' == m.value for m in app.markdown))
        self.assertTrue(any("スクリーンショット" in m.value for m in app.markdown))
        self.assertEqual(app.session_state["user_id"], "P0427")
        self.assertEqual(app.session_state["_authenticated_user_id"], "P0427")
        self.assertEqual(app.session_state["new_user_id"], "P0427")
        self.assertNotIn("ニュース推薦を開始", [b.label for b in app.button])
        self.learning.assert_not_called()
        app.run()
        self.assertFalse(app.exception)
        self.register.assert_called_once()
        self.assertEqual(app.session_state["new_user_id"], "P0427")
        self.click(app, "アプリの使用を開始する")
        self.register.assert_called_once()
        self.assertNotIn("new_user_id", app.session_state)
        self.assertEqual(app.session_state["user_id"], "P0427")
        self.assertIsNone(app.session_state["app_mode"])
        self.assertIn("ニュース推薦を開始", [b.label for b in app.button])
        self.assertIn("対話モードへ", [b.label for b in app.button])
        self.assertFalse(app.success)

    def test_failure_stays_on_registration_and_retry_reuses_request(self):
        self.register.side_effect = [RuntimeError("internal database error"), "P0427"]
        app = self.app()
        self.submit_registration(app)
        self.assertTrue(app.error)
        self.assertNotIn("internal", app.error[0].value)
        self.assertIsNone(app.session_state["user_id"])
        self.assertNotIn("_authenticated_user_id", app.session_state)
        self.assertNotIn("new_user_id", app.session_state)
        self.assertNotIn("アプリの使用を開始する", [b.label for b in app.button])
        request = app.session_state["pending_registration_request"]
        app.run()
        self.assertEqual(self.register.call_count, 1)
        self.click(app, "登録する")
        self.assertEqual(self.register.call_count, 2)
        self.assertEqual([call.args[1] for call in self.register.call_args_list], [request, request])
        self.assertEqual(app.session_state["new_user_id"], "P0427")

    def test_existing_login_goes_directly_to_existing_mode_selection(self):
        app = self.app(registering=False)
        app.text_input(key="participant_login_id").set_value("P0042")
        self.click(app, "ログイン")
        self.register.assert_not_called()
        self.assertEqual(app.session_state["user_id"], "P0042")
        self.assertNotIn("new_user_id", app.session_state)
        self.assertNotIn("アプリの使用を開始する", [b.label for b in app.button])
        self.assertIn("ニュース推薦を開始", [b.label for b in app.button])
        self.assertIn("対話モードへ", [b.label for b in app.button])


if __name__ == "__main__":
    unittest.main()
