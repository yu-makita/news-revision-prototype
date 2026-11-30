import unittest
from streamlit.testing.v1 import AppTest
from test_opinion_structure import axis_data, fallback_data


class OpinionSliderTests(unittest.TestCase):
    def app(self, data=None):
        data = axis_data() if data is None else data
        script = f'''
import streamlit as st
from participant_ui import render_mode_switch, render_opinion_selector
st.session_state.update(user_id="tester", _authenticated_user_id="tester", _admin_user_id="tester")
render_mode_switch()
render_opinion_selector({data!r}, "opinion_selection_n1", developer=st.session_state.ui_mode == "開発者")
'''
        app = AppTest.from_string(script, default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def test_position_changes_text_without_confirming_answer(self):
        app = self.app()
        self.assertEqual(app.select_slider[0].value, 4)
        self.assertNotIn("opinion_selection_n1", app.session_state)
        for number in range(1, 8):
            app.select_slider[0].set_value(number).run()
            visible = " ".join(m.value for m in app.markdown)
            self.assertIn(f"主軸の意見{number}", visible)
            self.assertNotIn(f"主軸の意見{number % 7 + 1}", visible)
            self.assertNotIn("opinion_selection_n1", app.session_state)
        app.button(key="participant_opinion_selection_n1_axis").click().run()
        self.assertEqual(app.session_state["opinion_selection_n1"], "7")

    def test_default_middle_can_be_explicitly_selected(self):
        app = self.app()
        app.button(key="participant_opinion_selection_n1_axis").click().run()
        self.assertEqual(app.session_state["opinion_selection_n1"], "4")

    def test_choices_are_exclusive_and_modes_keep_selection_and_preview(self):
        app = self.app()
        for number in (8, 9, 10):
            app.button(key=f"participant_opinion_selection_n1_{number}").click().run()
            self.assertEqual(app.session_state["opinion_selection_n1"], str(number))
        app.select_slider[0].set_value(2).run()
        self.assertEqual(app.session_state["opinion_selection_n1"], "10")
        app.radio(key="ui_mode").set_value("開発者").run()
        self.assertEqual(len(app.select_slider), 0)
        self.assertEqual(app.radio(key="opinion_selection_n1_developer_radio").value, "10")
        self.assertEqual(app.session_state["opinion_selection_n1"], "10")
        self.assertIn("生成内容の詳細", [e.label for e in app.expander])
        app.radio(key="opinion_selection_n1_developer_radio").set_value("2").run()
        self.assertEqual(app.session_state["opinion_selection_n1"], "2")
        app.radio(key="opinion_selection_n1_developer_radio").set_value("none").run()
        self.assertEqual(app.session_state["opinion_selection_n1"], "none")
        app.radio(key="ui_mode").set_value("ユーザー").run()
        self.assertEqual(app.session_state["opinion_selection_n1"], "none")
        self.assertEqual(app.select_slider[0].value, 2)
        self.assertFalse(app.exception)

    def test_legacy_and_fallback_use_independent_choices_in_both_modes(self):
        legacy = axis_data()
        del legacy["generation_version"]
        for data in (legacy, fallback_data()):
            app = self.app(data)
            for mode in ("ユーザー", "開発者"):
                app.radio(key="ui_mode").set_value(mode).run()
                self.assertEqual(len(app.select_slider), 0)
                for option in range(1, 11):
                    if mode == "ユーザー":
                        app.button(key=f"participant_opinion_selection_n1_{option}").click().run()
                    else:
                        app.radio(key="opinion_selection_n1_developer_radio").set_value(str(option)).run()
                    self.assertEqual(app.session_state["opinion_selection_n1"], str(option))
                self.assertFalse(app.exception)

    def test_unconfirmed_preview_is_not_selected_by_switching_modes(self):
        app = self.app()
        app.select_slider[0].set_value(6).run()
        app.radio(key="ui_mode").set_value("開発者").run()
        self.assertIsNone(app.radio(key="opinion_selection_n1_developer_radio").value)
        self.assertNotIn("opinion_selection_n1", app.session_state)
        app.radio(key="ui_mode").set_value("ユーザー").run()
        self.assertEqual(app.select_slider[0].value, 6)
        self.assertNotIn("opinion_selection_n1", app.session_state)

    def test_developer_lists_all_texts_and_uses_same_ids(self):
        app = self.app()
        app.radio(key="ui_mode").set_value("開発者").run()
        radio = app.radio(key="opinion_selection_n1_developer_radio")
        self.assertEqual(len(radio.options), 11)
        for i in range(1, 11):
            expected = f"主軸の意見{i}" if i <= 7 else f"別の意見{i}"
            self.assertIn(expected, radio.options[i - 1])
        self.assertTrue(radio.options[0].startswith("主軸 1"))
        self.assertTrue(radio.options[7].startswith("別視点 8"))
        for i in (1, 4, 7, 8, 10):
            app.radio(key="opinion_selection_n1_developer_radio").set_value(str(i)).run()
            self.assertEqual(app.session_state["opinion_selection_n1"], str(i))
        app.radio(key="ui_mode").set_value("ユーザー").run()
        app.button(key="participant_opinion_selection_n1_axis").click().run()
        app.radio(key="ui_mode").set_value("開発者").run()
        self.assertEqual(app.radio(key="opinion_selection_n1_developer_radio").value, "4")


if __name__ == "__main__":
    unittest.main()
