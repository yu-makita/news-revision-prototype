"""UI regression tests without network, database, or model calls."""
import unittest
from streamlit.testing.v1 import AppTest

SCRIPT = '''
import streamlit as st
from participant_ui import *
st.session_state.update(user_id="tester", _authenticated_user_id="tester", _admin_user_id="tester")
render_mode_switch()
if is_user_mode():
    render_opinion_editor("n1", "意見の下書き", False)
    render_reason_input("n1", False)
    render_rating("tendency_rating_n1_0")
    render_opinion_choices({str(i): "意見全文" + str(i) for i in range(1, 11)} | {"none": "該当する意見がない"}, "opinion_selection_n1")
else:
    st.text_area("開発者の意見", key="review_user_opinion_n1")
    st.text_area("開発者の理由", value="AIの長い推論", key="review_difference_reason_n1")
    st.radio("開発者の評価", ("合っている", "一部合っている", "違う", "判断できない"), index=None, key="tendency_rating_n1_0")
'''

class ParticipantUITests(unittest.TestCase):
    def app(self):
        app = AppTest.from_string(SCRIPT).run()
        self.assertFalse(app.exception)
        return app

    def test_four_radio_choices_require_explicit_selection(self):
        app = self.app()
        rating = app.radio(key="tendency_rating_n1_0")
        self.assertEqual(rating.options, ["合っている", "一部合っている", "違う", "判断できない"])
        self.assertIsNone(rating.value)
        self.assertFalse(app.select_slider)
        self.assertFalse(any(w.label in ("この評価を選ぶ", "判断できない") for w in app.checkbox))

    def test_default_hides_reason_and_editor(self):
        app = self.app()
        self.assertEqual(app.radio(key="ui_mode").value, "ユーザー")
        self.assertNotIn("AIの長い推論", str(app))
        self.assertFalse(any(t.key == "review_user_opinion_n1" for t in app.text_area))
        self.assertIsNone(app.session_state["tendency_rating_n1_0"])

    def test_partial_and_unable_to_judge_are_distinct_radio_choices(self):
        app = self.app()
        app.radio(key="tendency_rating_n1_0").set_value("一部合っている").run()
        self.assertEqual(app.session_state["tendency_rating_n1_0"], "一部合っている")
        app.radio(key="tendency_rating_n1_0").set_value("判断できない").run()
        self.assertEqual(app.session_state["tendency_rating_n1_0"], "判断できない")

    def test_mode_switch_preserves_inputs(self):
        app = self.app()
        app.radio(key="participant_edit_n1").set_value("修正する").run()
        app.text_area(key="review_user_opinion_n1").set_value("本人の修正").run()
        app.text_area(key="participant_reason_text_n1").set_value("本人の理由").run()
        app.radio(key="tendency_rating_n1_0").set_value("合っている").run()
        app.radio(key="ui_mode").set_value("開発者").run()
        self.assertEqual(app.text_area(key="review_user_opinion_n1").value, "本人の修正")
        self.assertEqual(app.radio(key="tendency_rating_n1_0").value, "合っている")
        app.radio(key="tendency_rating_n1_0").set_value("違う").run()
        app.radio(key="ui_mode").set_value("ユーザー").run()
        self.assertEqual(app.radio(key="tendency_rating_n1_0").value, "違う")
        self.assertEqual(app.text_area(key="participant_reason_text_n1").value, "本人の理由")
        self.assertFalse(app.exception)

    def test_all_opinions_selectable_and_retained(self):
        app = self.app()
        self.assertEqual(len(app.expander), 10)
        for option in range(1, 11):
            app.button(key=f"participant_opinion_selection_n1_{option}").click().run()
            self.assertEqual(app.session_state["opinion_selection_n1"], str(option))
        app.radio(key="ui_mode").set_value("開発者").run()
        app.radio(key="ui_mode").set_value("ユーザー").run()
        self.assertEqual(app.session_state["opinion_selection_n1"], "10")
        app.button(key="participant_opinion_selection_n1_none").click().run()
        self.assertEqual(app.session_state["opinion_selection_n1"], "none")

    def test_category_does_not_fill_reason(self):
        app = self.app()
        app.radio(key="participant_reason_category_n1").set_value("重視することが違う").run()
        self.assertEqual(app.session_state["participant_reason_text_n1"], "")

    def test_collapsing_editor_preserves_edit(self):
        app = self.app()
        app.radio(key="participant_edit_n1").set_value("修正する").run()
        app.text_area(key="review_user_opinion_n1").set_value("修正した意見").run()
        app.radio(key="participant_edit_n1").set_value("このままでよい").run()
        app.run()
        self.assertEqual(app.session_state["review_user_opinion_n1"], "修正した意見")
        self.assertFalse(any(t.key == "review_user_opinion_n1" for t in app.text_area))

    def test_unrated_remains_unrated_after_mode_switch(self):
        app = self.app()
        app.radio(key="ui_mode").set_value("開発者").run()
        self.assertIsNone(app.radio(key="tendency_rating_n1_0").value)
        app.radio(key="ui_mode").set_value("ユーザー").run()
        self.assertIsNone(app.session_state["tendency_rating_n1_0"])

    def test_news_list_keeps_summaries_collapsed_and_selects(self):
        app = AppTest.from_string('''
import streamlit as st
from participant_ui import render_mode_switch, render_news_list
render_mode_switch()
news = [{"news_id": str(i), "title": f"記事{i}", "summary": f"概要{i}", "category": "社会"} for i in range(9)]
def select(news_id, items, recommended):
    st.session_state["chosen_news"] = news_id
render_news_list(news, news[0], select)
''').run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.expander), 0)
        self.assertNotIn("概要8", " ".join(m.value for m in app.markdown))
        app.button(key="participant_news_8_8").click().run()
        self.assertNotIn("chosen_news", app.session_state)
        self.assertIn("概要8", " ".join(m.value for m in app.markdown))
        app.button(key="participant_news_confirm").click().run()
        self.assertEqual(app.session_state["chosen_news"], "8")

    def test_long_news_title_keeps_separate_category_and_full_preview(self):
        title = "AIが数学の難問を解決、人間による検証と理解をどこまで求めるべきかを考える新しい研究の取り組み"
        app = AppTest.from_string(f'''
import streamlit as st
from participant_ui import render_news_list
news = [{{"news_id": "long", "title": {title!r}, "category": "科学", "summary": "記事概要"}}]
def select(*args):
    st.session_state["confirmed"] = True
render_news_list(news, news[0], select)
''').run()
        card = app.button(key="participant_news_long_0")
        self.assertEqual(card.label.split("\n\n"), ["✨ AIのおすすめ · 科学", title])
        card.click().run()
        self.assertFalse(app.exception)
        self.assertNotIn("confirmed", app.session_state)
        self.assertIn(title, " ".join(m.value for m in app.markdown))
        app.button(key="participant_news_confirm").click().run()
        self.assertTrue(app.session_state["confirmed"])

if __name__ == "__main__":
    unittest.main()
