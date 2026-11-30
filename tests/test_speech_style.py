import json
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from speech_style import PRESETS, initial_profile, apply_speech_style


class SpeechStyleTests(unittest.TestCase):
    def test_defaults_and_all_six_presets(self):
        self.assertEqual(initial_profile(), {"version": 1, "preset_id": "neutral"})
        self.assertEqual(initial_profile("unknown")["preset_id"], "neutral")
        self.assertEqual(len(PRESETS), 6)
        for style in PRESETS:
            self.assertEqual(initial_profile(style)["preset_id"], style)

    def test_registration_cards_and_profile_cards_are_isolated(self):
        script = '''
import streamlit as st
from user_form import show_user_registration_form, show_user_edit_form
st.session_state.setdefault("user_id", "P1")
editing = st.checkbox("プロフィール")
if editing:
    result = show_user_edit_form({"speech_style_id": "polite"})
else:
    result = show_user_registration_form()
st.session_state["result"] = result
'''
        app = AppTest.from_string(script, default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["result"]["speech_style_id"], "neutral")
        for style in PRESETS:
            app.button(key=f"speech_card_registration_speech_style_{style}").click().run()
            self.assertEqual(app.session_state["result"]["speech_style_id"], style)
        app.checkbox[0].check().run()
        self.assertEqual(app.session_state["result"]["speech_style_id"], "polite")
        app.button(key="speech_card_profile_speech_style_P1_dialect").click().run()
        self.assertEqual(app.session_state["result"]["speech_style_id"], "dialect")
        app.session_state["user_id"] = "P2"
        app.run()
        self.assertEqual(app.session_state["result"]["speech_style_id"], "polite")
        self.assertFalse(app.exception)

    def test_expression_pass_preserves_content_and_prioritizes_style_corrections(self):
        original = "費用が増える場合は、導入に反対する。安全なら検討したい。"
        for style in PRESETS:
            with patch("llm.call_llm", return_value="口調を整えた文章") as llm:
                self.assertEqual(apply_speech_style(original, style, "強い言葉を控える"), "口調を整えた文章")
            prompt = llm.call_args.args[0]
            self.assertIn(original, prompt)
            self.assertIn(PRESETS[style][0], prompt)
            self.assertIn("情報量をすべて保持", prompt)
            self.assertIn("初期設定より訂正を優先", prompt)
        with patch("llm.call_llm") as llm:
            self.assertEqual(apply_speech_style(original), original)
            llm.assert_not_called()

    def test_dialogue_semantic_prompt_does_not_depend_on_style(self):
        import dialogue_generator as generator
        prompts = []
        for style in PRESETS:
            with patch.object(generator, "call_llm", return_value="安全なら導入を検討したい。") as llm, patch("speech_style.apply_speech_style", return_value="発言") as render:
                generator.generate_dialogue_turn("P1", {"profile": {}, "style_instructions": ["断定を避ける"]},
                                                 {"text": "技術導入"}, [], [], speech_style_id=style)
            prompts.append(llm.call_args.kwargs["prompt"])
            self.assertEqual(render.call_args.args[1], style)
            self.assertIn("断定を避ける", render.call_args.args[2])
        self.assertTrue(all(prompt == prompts[0] for prompt in prompts))

    def test_review_analysis_does_not_depend_on_style_and_raw_inputs_stay_intact(self):
        import review_generator as generator
        prompts = []
        for style in PRESETS:
            with patch.object(generator, "call_llm", return_value=json.dumps({"difference_reason": "分析"})) as llm, patch("speech_style.apply_speech_style", return_value="表現調整後") as render:
                result = generator.generate_review({"title": "記事"}, "none", "", "本人の自由記述",
                    {"predicted_opinion_id": "1", "predicted_opinion_text": "予測"}, speech_style_id=style)
            prompts.append(llm.call_args.args[0])
            self.assertEqual(render.call_args.args, ("本人の自由記述", style))
            self.assertEqual(result["difference_reason"], "分析")
        self.assertTrue(all(prompt == prompts[0] for prompt in prompts))

    def test_candidate_generation_and_prediction_do_not_use_speech_style(self):
        import opinion_generator as generator
        from test_opinion_structure import axis_data
        prompts = []
        with patch("speech_style.apply_speech_style", side_effect=AssertionError("style must not enter prediction")):
            for style in PRESETS:
                with patch.object(generator, "get_user", return_value={"speech_style_id": style}), patch.object(generator, "fetch_value_rag", return_value={"topic_memories": [], "individual_values": [], "common_values": []}), patch.object(generator, "call_llm", return_value=json.dumps({"predicted_opinion_id": 1, "prediction_reason": "理由", "inferred_tendencies": []})) as llm:
                    generator.predict_user_opinion("P1", {"title": "記事"}, axis_data())
                prompts.append(llm.call_args.args[0])
            with patch.object(generator, "get_article_text", return_value="本文"), patch.object(generator, "call_llm", return_value=json.dumps(axis_data())):
                self.assertEqual(generator.generate_opinion_candidates({"title": "記事"}), axis_data())
        self.assertTrue(all(prompt == prompts[0] for prompt in prompts))

    def test_registration_and_profile_pages_pass_selected_style_to_storage(self):
        registration = '''
import streamlit as st
from unittest.mock import patch
from pages.register_page import show_register_page
def register(profile, request_id, access_code=None):
    st.session_state["saved_profile"] = profile
    return "P1"
if "saved_profile" not in st.session_state:
    with patch("pages.register_page.register_user", side_effect=register), patch("pages.register_page.valid_invite", return_value=True), patch("pages.register_page.sign_in"):
        show_register_page()
'''
        app = AppTest.from_string(registration, default_timeout=30).run()
        app.button(key="speech_card_registration_speech_style_frank").click().run()
        app.text_input(key="registration_login_code").set_value("test-login-code-123").run()
        app.text_input(key="registration_login_confirmation").set_value("test-login-code-123").run()
        next(b for b in app.button if b.label == "登録する").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["saved_profile"]["speech_style_id"], "frank")
        profile = '''
import streamlit as st
from unittest.mock import patch
from pages.edit_profile_page import show_edit_profile_page
st.session_state.user_id = "P1"
def update(uid, profile):
    st.session_state["saved_profile"] = dict(profile, owner=uid)
    return True
if "saved_profile" not in st.session_state:
    with patch("pages.edit_profile_page.get_user", return_value={"speech_style_id": "frank"}), patch("pages.edit_profile_page.update_user", side_effect=update):
        show_edit_profile_page()
'''
        app = AppTest.from_string(profile, default_timeout=30).run()
        app.button(key="speech_card_profile_speech_style_P1_dialect").click().run()
        next(b for b in app.button if b.label == "変更を保存").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["saved_profile"]["speech_style_id"], "dialect")
        self.assertEqual(app.session_state["saved_profile"]["owner"], "P1")


if __name__ == "__main__":
    unittest.main()
