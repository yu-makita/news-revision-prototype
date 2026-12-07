"""Both modes can start an unshared registered persona; only own turns are editable."""
import unittest
from streamlit.testing.v1 import AppTest


SCRIPT = '''
import copy
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
import streamlit as st
import access_control as access
import database
import dialogue_data_interface as interface
import pages.dialogue_page as page
from postgres_storage import PostgresDatabase
from participant_ui import render_mode_switch

st.session_state.setdefault("user_id", "P1")
st.session_state.setdefault("_authenticated_user_id", "P1")
st.session_state.setdefault("_admin_user_id", "P1")
render_mode_switch()

class Connection:
    @contextmanager
    def transaction(self):
        yield

    def execute(self, query, params=()):
        assert "avatar_sharing_grants" not in query
        if "user_id<>" in query:
            return SimpleNamespace(fetchall=lambda: [("P2", "田中 太郎", 32, "製造部", "主任"), ("P3", "田中 太郎", None, "", "")])
        if query.startswith("SELECT 1"):
            return SimpleNamespace(fetchone=lambda: (1,) if params[0] in ("P1", "P2", "P3") else None)
        if query.startswith("SELECT profile"):
            return SimpleNamespace(fetchone=lambda: ({"version": 1, "preset_id": "neutral"},))
        raise AssertionError("unexpected SQL")

@contextmanager
def connection():
    yield Connection()

backend = PostgresDatabase()
def profile(uid):
    access.require_owner(uid)
    return {"big5": {}, "occupation": "非表示プロフィール", "speech_style_id": "neutral"}

def generate(**kwargs):
    st.session_state["generated_for"] = kwargs["speaker_user_id"]
    return {"content": "表示する発言 " + kwargs["speaker_user_id"], "llm_elapsed": 0., "total_elapsed": 0.}

def save(**kwargs):
    st.session_state["captured_dialogue_save"] = copy.deepcopy(kwargs)
    return True

with patch("experiment_usage.record_completed_usage"), patch.object(database, "get_spreadsheet", return_value=backend), \
     patch.object(backend, "connection", side_effect=connection), \
     patch.object(interface, "get_user", side_effect=profile), \
     patch.object(interface, "fetch_value_rag", return_value={"topic_memories": ["非表示RAG記憶"], "individual_values": [], "common_values": []}), \
     patch.object(page, "get_all_daily_news", return_value=[]), \
     patch.object(page, "generate_dialogue_turn", side_effect=generate), \
     patch.object(page, "render_type_selector", return_value={"selected_type": "style", "final_type": "style", "input_kind": "replacement"}), \
     patch.object(page, "analyze_dialogue_corrections", return_value=[]), \
     patch.object(page, "save_dialogue_session_result", side_effect=save):
    page.show_dialogue_page()
'''


class DialogueAccessTests(unittest.TestCase):
    def test_partner_selection_generation_and_own_correction_in_both_modes(self):
        for mode in ("ユーザー", "開発者"):
            with self.subTest(mode=mode):
                app = AppTest.from_string(SCRIPT, default_timeout=30).run()
                app.radio(key="ui_mode").set_value(mode).run()
                self.assertEqual(app.selectbox(key="dlg_select_partner_box").options, ["田中 太郎｜32歳｜製造部 主任（P2）", "田中 太郎（P3）"])
                app.selectbox(key="dlg_select_partner_box").select("P2").run()
                app.radio(key="dlg_topic_type_radio").set_value("自由なテーマを入力する").run()
                app.text_area(key="dlg_free_topic_text").set_value("今回の話題").run()
                next(b for b in app.button if b.label == "対話を開始する").click().run()
                self.assertFalse(app.exception)
                self.assertEqual(app.session_state["dlg_status"], "chat")
                for uid in ("P1", "P2"):
                    app.button(key="dlg_generate_next_btn").click().run()
                    self.assertFalse(app.exception)
                    self.assertEqual(app.session_state["generated_for"], uid)
                keys = [b.key for b in app.button]
                self.assertIn("edit_btn_msg_1", keys)
                self.assertNotIn("edit_btn_msg_2", keys)
                visible = " ".join(m.value for m in app.markdown)
                self.assertNotIn("非表示プロフィール", visible)
                self.assertNotIn("非表示RAG記憶", visible)
                app.session_state["dlg_editing_msg_id"] = "msg_2"
                app.run()
                self.assertIsNone(app.session_state["dlg_editing_msg_id"])
                self.assertFalse(any(t.key and t.key.startswith("dlg_correction_input_") for t in app.text_area))
                app.button(key="edit_btn_msg_1").click().run()
                editor = next(t for t in app.text_area if t.key.startswith("dlg_correction_input_"))
                editor.set_value("自分の発言の訂正").run()
                next(b for b in app.button if b.label == "訂正を確定する").click().run()
                app.button(key="dlg_finish_btn").click().run()
                next(b for b in app.button if b.label == "評価結果を保存して終了する").click().run()
                self.assertFalse(app.exception)
                saved = app.session_state["captured_dialogue_save"]
                self.assertEqual((saved["user_a_id"], saved["user_b_id"]), ("P1", "P2"))
                self.assertEqual([c["msg_id"] for c in saved["corrections"]], ["msg_1"])


if __name__ == "__main__":
    unittest.main()
