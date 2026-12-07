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

    def test_dialogue_combines_each_preset_with_content_in_one_call(self):
        import dialogue_generator as generator
        for style in PRESETS:
            with patch.object(generator, "call_llm", return_value="安全なら導入を検討したい。") as llm, patch("speech_style.apply_speech_style") as render:
                result = generator.generate_dialogue_turn("P1", {"profile": {}, "style_instructions": ["断定を避ける"]},
                                                         {"text": "技術導入"}, [], [], speech_style_id=style)
            llm.assert_called_once()
            render.assert_not_called()
            prompt = llm.call_args.kwargs["prompt"]
            self.assertIn(PRESETS[style][1], prompt)
            self.assertIn("断定を避ける", prompt)
            self.assertEqual(llm.call_args.kwargs["thinking_level"], "low")
            self.assertEqual(result["content"], "安全なら導入を検討したい。")

    def test_all_presets_supply_examples_and_expression_only_instructions(self):
        from speech_style import speech_style_prompt
        for style, (_, example, instruction) in PRESETS.items():
            with self.subTest(style=style):
                prompt = speech_style_prompt(style, "敬語にする", current_overrides="今はタメ口にする")
                self.assertIn(example, prompt)
                self.assertIn(instruction, prompt)
                self.assertIn("口調だけを参考", prompt)
                self.assertIn("現在の対話中訂正を優先", prompt)
                self.assertIn("新しい意見や理由を追加しない", prompt)
                self.assertIn("相手の話し方を自分の話し方として採用しない", prompt)
                self.assertIn("【本人の過去の話し方訂正】\n敬語にする", prompt)
                self.assertIn("【本人の現在の対話中の話し方訂正】\n今はタメ口にする", prompt)
        frank = speech_style_prompt("frank")
        for phrase in ("タメ口・常体", "です・ます調は原則使用しない", "〜だよね", "〜かな", "〜と思うな", "すべての語尾を同じ形にしない", "無理に若者言葉やスラングを使わない"):
            self.assertIn(phrase, frank)

    def test_each_speaker_has_separate_preset_and_correction_priority(self):
        import dialogue_generator as generator
        prompts = []
        for uid, style, past, current in (("P1", "frank", "敬語にする", "タメ口に戻す"),
                                          ("P2", "dialect", "方言は控えめに", "")):
            corrections = [{"msg_id": "msg_1", "final_type": "style", "correction_text": current}] if current else []
            with patch.object(generator, "call_llm", return_value="安全なら検討する。") as generate, patch("llm.call_llm") as adjust:
                generator.generate_dialogue_turn(uid, {"profile": {"speech_style_id": style}, "style_instructions": [past]},
                                                 {"text": "技術導入"}, [], corrections)
                generate.assert_called_once()
                adjust.assert_not_called()
                prompts.append(generate.call_args.kwargs["prompt"])
            self.assertIn(PRESETS[style][1], prompts[-1])
            self.assertIn(past, prompts[-1])
        self.assertIn("【本人の現在の対話中の話し方訂正】\nタメ口に戻す", prompts[0])
        self.assertNotIn("タメ口に戻す", prompts[1])
        self.assertNotIn("方言は控えめに", prompts[0])

    def test_review_analysis_does_not_depend_on_style_and_raw_inputs_stay_intact(self):
        import review_generator as generator
        prompts = []
        for style in PRESETS:
            with patch.object(generator, "call_llm", return_value=json.dumps({"difference_reason": "分析"})) as llm, patch("speech_style.apply_speech_style", return_value="表現調整後") as render:
                result = generator.generate_review({"title": "記事"}, "none", "", "本人の自由記述",
                    {"predicted_opinion_id": "1", "predicted_opinion_text": "予測"}, speech_style_id=style)
            prompts.append(llm.call_args.args[0])
            render.assert_not_called()
            self.assertEqual(result["user_opinion"], "本人の自由記述")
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
    st.session_state["registered_with_access_code"] = access_code
    st.session_state["saved_profile"] = profile
    return "P1"
if "saved_profile" not in st.session_state:
    with patch("pages.register_page.register_user", side_effect=register), patch("pages.register_page.sign_in"):
        show_register_page()
'''
        app = AppTest.from_string(registration, default_timeout=30).run()
        app.text_input(key="basic_profile_new_display_name").set_value("登録テスト").run()
        app.button(key="speech_card_registration_speech_style_frank").click().run()
        self.assertFalse(any(any(word in t.label for word in ("ログインコード", "招待", "紹介")) for t in app.text_input))
        next(b for b in app.button if b.label == "登録する").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["saved_profile"]["speech_style_id"], "frank")
        self.assertIsNone(app.session_state["registered_with_access_code"])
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
        app.text_input(key="basic_profile_P1_display_name").set_value("編集テスト").run()
        app.button(key="speech_card_profile_speech_style_P1_dialect").click().run()
        next(b for b in app.button if b.label == "変更を保存").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["saved_profile"]["speech_style_id"], "dialect")
        self.assertEqual(app.session_state["saved_profile"]["owner"], "P1")


if __name__ == "__main__":
    unittest.main()
