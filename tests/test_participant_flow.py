"""Exercise the real participant page through Streamlit, with external IO mocked."""
import unittest
from test_opinion_structure import axis_data

from streamlit.testing.v1 import AppTest


SCRIPT = '''
import copy
from unittest.mock import patch
import streamlit as st
import pages.avatar_page as page
from participant_ui import render_mode_switch

if "user_id" not in st.session_state:
    st.session_state.update(
        user_id="test-user", current_session_id="test-session",
        selected_news={"news_id": "n1", "title": "テスト記事", "summary": "記事の概要"},
        summary_news_id="n1",
        opinion_candidates={"main_issue": "争点", "gradient_opinions": [f"候補{i}" for i in range(1, 8)],
            "alternative_perspectives": [{"perspective": "別視点", "opinion": f"候補{i}"} for i in range(8, 11)]},
        opinion_prediction={"predicted_opinion_id": "1", "predicted_opinion_text": "AIの予測意見",
            "prediction_reason": "秘密の予測理由", "inferred_tendencies": ["判断の仮説"]})

def save(**kwargs):
    st.session_state["captured_save"] = copy.deepcopy(kwargs)
    return "test-correction"

# 評価原本へ渡す値を外部保存せず記録する関数
def feedback(**kwargs):
    st.session_state["captured_feedback"] = copy.deepcopy(kwargs)


def review(**kwargs):
    st.session_state["captured_review"] = copy.deepcopy(kwargs)
    return {"user_opinion": "本人の意見の下書き", "difference_reason": "秘密の長い推論"}

st.session_state.update(_authenticated_user_id="test-user", _admin_user_id="test-user")
render_mode_switch()
with patch("experiment_usage.record_completed_usage"), patch.object(page, "generate_review", side_effect=review), \
     patch.object(page, "get_speech_style", return_value={"version": 1, "preset_id": "neutral"}), \
     patch.object(page, "save_correction", side_effect=save), \
     patch.object(page, "save_value_feedback", side_effect=feedback), \
     patch.object(page, "save_memory"), \
     patch.object(page, "save_value_feedback_records"), \
     patch.object(page, "schema_enabled", return_value=False), \
     patch("correction_jobs.deferred_enabled", return_value=False):
    page.show_avatar_page()
'''


class ParticipantFlowTests(unittest.TestCase):
    def app(self, data=None):
        script = SCRIPT
        if data is not None:
            script = script.replace("render_mode_switch()", f'''if "new_candidates_loaded" not in st.session_state:
    st.session_state.opinion_candidates = {data!r}
    st.session_state.new_candidates_loaded = True
render_mode_switch()''')
        app = AppTest.from_string(script, default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def review(self, app):
        app.button(key="participant_opinion_selection_n1_10").click().run()
        next(b for b in app.button if b.label.startswith("次へ進む")).click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.session_state["review_mode"])
        return app

    def test_category_only_saved_separately_from_reason(self):
        app = self.review(self.app())
        self.assertNotIn("秘密の", " ".join(m.value for m in app.markdown))
        self.assertEqual(app.radio(key="participant_reason_category_n1").label, "AIの予測とあなたの意見が違った理由は？")
        app.radio(key="participant_reason_category_n1").set_value("重視することが違う").run()
        app.radio(key="tendency_rating_n1_0").set_value("判断できない").run()
        app.button(key="final_save_n1").click().run()
        self.assertFalse(app.exception)
        saved = app.session_state["captured_save"]
        self.assertEqual(saved["selected_opinion_id"], "10")
        self.assertEqual(app.session_state["captured_feedback"]["feedback_items"][0]["user_rating"], "判断できない")
        self.assertEqual(saved["user_final_opinion"], "本人の意見の下書き")
        self.assertEqual(saved["user_final_difference_reason"], "")
        self.assertEqual(saved["ai_difference_reason"], "秘密の長い推論")
        self.assertEqual(saved["prediction"]["prediction_reason"], "秘密の予測理由")
        self.assertEqual(saved["opinion_candidates"]["participant_feedback"],
                         {"category": "重視することが違う", "text": ""})

    def test_unrated_save_blocked_and_optional_reason_can_be_empty(self):
        app = self.review(self.app())
        self.assertIsNone(app.radio(key="tendency_rating_n1_0").value)
        self.assertEqual(app.radio(key="tendency_rating_n1_0").options, ["合っている", "一部合っている", "違う", "判断できない"])
        app.button(key="final_save_n1").click().run()
        self.assertNotIn("captured_save", app.session_state)
        self.assertTrue(app.warning)
        app.radio(key="tendency_rating_n1_0").set_value("合っている").run()
        app.button(key="final_save_n1").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["captured_save"]["user_final_difference_reason"], "")
        self.assertEqual(app.session_state["captured_feedback"]["feedback_items"][0]["user_rating"], "合っている")

    def test_review_survives_mode_round_trip_and_saves_free_text(self):
        app = self.review(self.app())
        app.radio(key="participant_edit_n1").set_value("修正する").run()
        app.text_area(key="review_user_opinion_n1").set_value("本人が直した意見").run()
        app.text_area(key="participant_reason_text_n1").set_value("状況も考慮したい").run()
        app.radio(key="ui_mode").set_value("開発者").run()
        self.assertEqual(app.text_area(key="review_difference_reason_n1").value, "秘密の長い推論")
        app.radio(key="tendency_rating_n1_0").set_value("合っている").run()
        app.radio(key="ui_mode").set_value("ユーザー").run()
        self.assertEqual(app.radio(key="tendency_rating_n1_0").value, "合っている")
        app.button(key="final_save_n1").click().run()
        self.assertFalse(app.exception)
        saved = app.session_state["captured_save"]
        self.assertEqual(saved["user_final_opinion"], "本人が直した意見")
        self.assertEqual(saved["user_final_difference_reason"], "状況も考慮したい")

    # 同じ選択なら両表示モードが同じ候補と本文を差分生成へ渡すことを検証する関数
    def test_same_review_inputs_in_both_modes(self):
        captured=[]
        for mode in ('ユーザー','開発者'):
            app=self.app(axis_data())
            app.radio(key='ui_mode').set_value(mode).run()
            if mode=='ユーザー':
                app.button(key='participant_opinion_selection_n1_8').click().run()
            else:
                app.radio(key='opinion_selection_n1_developer_radio').set_value('8').run()
            next(b for b in app.button if b.label.startswith('次へ進む')).click().run()
            self.assertFalse(app.exception)
            captured.append(dict(app.session_state['captured_review']))
        self.assertEqual(captured[0],captured[1])
        self.assertEqual(captured[0]['opinion_candidates'],axis_data())

    def test_new_candidates_flow_to_review_and_save_in_both_modes(self):
        for mode, option in (("ユーザー", "4"), ("開発者", "8")):
            with self.subTest(mode=mode):
                data = axis_data()
                app = self.app(data)
                app.radio(key="ui_mode").set_value(mode).run()
                if option == "4":
                    app.button(key="participant_opinion_selection_n1_axis").click().run()
                else:
                    app.radio(key="opinion_selection_n1_developer_radio").set_value("8").run()
                next(b for b in app.button if b.label.startswith("次へ進む")).click().run()
                self.assertFalse(app.exception)
                expected = "主軸の意見4" if option == "4" else "別の意見8"
                self.assertEqual(app.session_state["captured_review"]["selected_opinion_text"], expected)
                # Also exercise the mode switch with the new preview state hidden in review.
                app.radio(key="ui_mode").set_value("ユーザー").run()
                app.radio(key="tendency_rating_n1_0").set_value("判断できない").run()
                app.button(key="final_save_n1").click().run()
                self.assertFalse(app.exception)
                saved = app.session_state["captured_save"]
                self.assertEqual(saved["selected_opinion_id"], option)
                self.assertEqual(saved["selected_opinion_text"], expected)
                self.assertEqual(saved["opinion_candidates"]["generation_version"], "axis_v2")
                self.assertEqual(saved["opinion_candidates"]["left_label"], data["left_label"])
                self.assertEqual(saved["opinion_candidates"]["axis_positions"], list(range(1, 8)))
                self.assertEqual(saved["prediction"]["predicted_opinion_id"], "1")


if __name__ == "__main__":
    unittest.main()
