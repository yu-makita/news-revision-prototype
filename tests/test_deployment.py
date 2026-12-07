import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

import access_control as access
import participant_auth as auth
import runtime_settings as settings


class DeploymentTests(unittest.TestCase):
    def test_login_hashes_are_salted_and_wrong_codes_fail(self):
        first = auth.password_hash("participant-code-123")
        second = auth.password_hash("participant-code-123")
        self.assertNotEqual(first, second)
        self.assertNotIn("participant-code-123", first)
        self.assertTrue(auth.verify_code("participant-code-123", first))
        self.assertFalse(auth.verify_code("wrong", first))
        self.assertFalse(auth.verify_code("anything", "invalid"))
        with self.assertRaises(ValueError):
            auth.password_hash("short")

    def test_registered_persona_reads_never_grant_write_access(self):
        with patch.object(access, "in_web_session", return_value=True), patch.object(access, "actor", return_value="P1"), patch("database.user_exists", side_effect=lambda uid: uid == "P2"):
            access.require_owner("P1", write=True)
            with self.assertRaises(PermissionError):
                access.require_owner("P2")
            with access.persona_access("P2"):
                access.require_owner("P2")
                with self.assertRaises(PermissionError):
                    access.require_owner("P2", write=True)
            with self.assertRaises(PermissionError):
                access.require_owner("P2")
            with self.assertRaises(PermissionError):
                with access.persona_access("P3"):
                    pass

    def test_database_denies_other_user_before_connecting(self):
        from postgres_storage import PostgresDatabase
        connect = Mock(side_effect=AssertionError("must not connect"))
        backend = PostgresDatabase(connect)
        with patch.object(access, "in_web_session", return_value=True), patch.object(access, "actor", return_value="P1"):
            for operation in (lambda: backend.records("users", "P2"), lambda: backend.save_speech_style("P2", "polite"),
                              lambda: backend.current_values("P2"), lambda: backend.append("corrections", {"user_id": "P2"})):
                with self.assertRaises(PermissionError):
                    operation()
        connect.assert_not_called()

    def test_ui_mode_forgery_does_not_authorize_management(self):
        script = '''
import streamlit as st
from participant_ui import render_mode_switch, is_user_mode
from pages.correction_ui import render_correction_editor
st.session_state.update(user_id="P1", _authenticated_user_id="P1", ui_mode="開発者")
render_mode_switch()
st.session_state["user_mode"] = is_user_mode()
try:
    render_correction_editor("P1")
except PermissionError:
    st.session_state["blocked"] = True
'''
        app = AppTest.from_string(script, default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertTrue(app.session_state["blocked"])
        self.assertTrue(app.session_state["user_mode"])
        self.assertEqual(len(app.radio), 0)

    def test_sign_in_clears_previous_participant_data_and_admin_role(self):
        app = AppTest.from_string('''
import streamlit as st
from access_control import sign_in, actor, is_admin
st.session_state.update(user_id="P1", _authenticated_user_id="P1", _admin_user_id="P1", old_draft="private")
sign_in("P2")
st.session_state["actor_after"] = actor()
st.session_state["admin_after"] = is_admin()
''').run()
        self.assertEqual(app.session_state["actor_after"], "P2")
        self.assertFalse(app.session_state["admin_after"])
        self.assertNotIn("old_draft", app.session_state)

    def test_cloud_secrets_bootstrap_before_imports_and_portable_certificate(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch("streamlit.secrets", {"GROQ_API_KEY": "fixture", "SUPABASE_DB_CA_CERT": "-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----"}), \
                patch.object(settings.tempfile, "gettempdir", return_value=directory):
            settings.bootstrap_streamlit()
            self.assertEqual(os.environ["GROQ_API_KEY"], "fixture")
            certificate = Path(os.environ["PGSSLROOTCERT"])
            self.assertEqual(certificate.parent, Path(directory))
            self.assertTrue(certificate.exists())

    def test_worker_exits_when_empty_and_reports_failed_jobs(self):
        import correction_worker as worker
        with patch.object(worker, "run_one", return_value={"processed": False, "success": True}) as run, patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(worker.main(["--max-jobs", "20"]), 0)
            run.assert_called_once()
        with patch.object(worker, "run_one", side_effect=[{"processed": True, "success": False}, {"processed": False, "success": True}]), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(worker.main(["--max-jobs", "20"]), 1)

    def test_worker_time_budget_prevents_claiming_another_job(self):
        import correction_worker as worker
        with patch.object(worker, "run_one", return_value={"processed": True, "success": True}) as run, \
                patch.object(worker.time, "perf_counter", side_effect=[0, 0, 2, 2]), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(worker.main(["--max-jobs", "20", "--max-seconds", "1"]), 0)
            run.assert_called_once()

    def test_app_boots_without_credentials_or_external_calls(self):
        # The public unauthenticated surface performs no database or model requests.
        with patch("database.get_spreadsheet", side_effect=AssertionError("unexpected DB request")):
            app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertEqual([t.label for t in app.text_input], ["参加者ID"])
        self.assertEqual([b.label for b in app.main.button], ["ログイン", "新規登録", "参加者IDをお忘れの場合", "管理者モードへ"])
        self.assertTrue(any("本人確認なし" in t.value for t in app.caption))

    def test_gemini_supports_dialogue_analysis_schema(self):
        from llm import gemini_client
        from types import SimpleNamespace
        client = Mock()
        client.models.generate_content.return_value = SimpleNamespace(text='{"results":[]}', usage_metadata=None, candidates=[SimpleNamespace(finish_reason="STOP")])
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fixture"}), patch.object(gemini_client.genai, "Client", return_value=client):
            result = gemini_client.call_llm("analysis", json_schema={"type": "object", "properties": {"results": {"type": "array", "items": {"type": "string"}}}})
        self.assertEqual(result, '{"results":[]}')
        config = client.models.generate_content.call_args.kwargs["config"]
        self.assertEqual(config.response_mime_type, "application/json")
        self.assertIsNotNone(config.response_json_schema)

    def test_model_errors_do_not_leak_request_or_secrets(self):
        import llm
        with patch.object(llm, "_provider_call", side_effect=RuntimeError("https://example.invalid?key=secret-key private-text")):
            with self.assertRaises(RuntimeError) as error:
                llm.call_llm("private-text")
        self.assertNotIn("secret-key", str(error.exception))
        self.assertNotIn("private-text", str(error.exception))


if __name__ == "__main__":
    unittest.main()
