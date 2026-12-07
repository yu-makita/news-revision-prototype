"""ニュース意見選択UIと専用保存・RAG経路の回帰テスト。"""
import copy
import json
import socket
import unittest
from unittest.mock import Mock, MagicMock, patch

from test_value_pipeline import FakeSpreadsheet, feedback
from value_models import RATINGS, correction_record, individual_from_feedback
from value_store import ValueStore, setup_value_sheets, HEADERS
from value_learning import persist_news_learning, generate_common_candidates, confirm_common_value, confirmed_common_values
from correction_types import (CORRECTION_TYPES, NEWS_OPINION_TYPE, allows_value_feedback,
                              effective_corrections, revise_correction)
from value_rag import fetch_value_rag


class Session(dict):
    # Streamlitと同じ属性参照を提供する関数
    def __getattr__(self, key):
        return self[key]

    # Streamlitと同じ属性設定を提供する関数
    def __setattr__(self, key, value):
        self[key] = value


class NewsOpinionFlowTests(unittest.TestCase):
    # クラウド接続と実LLMを禁止してモック保存先を準備する関数
    def setUp(self):
        for target in ("socket.socket.connect", "socket.getaddrinfo", "database.get_spreadsheet", "llm.call_llm"):
            guard = patch(target, side_effect=AssertionError("external call forbidden"))
            guard.start()
            self.addCleanup(guard.stop)
        self.book = FakeSpreadsheet()
        setup_value_sheets(self.book, apply=True)
        self.store = ValueStore(self.book)
        self.saved = {}
        guard = patch("pinecone_client.save_memory", side_effect=self.save)
        guard.start()
        self.addCleanup(guard.stop)

    # 本番の代わりにメモリへ検索レコードを保存する関数
    def save(self, **kwargs):
        self.saved[(kwargs["user_id"], kwargs["memory_id"])] = copy.deepcopy(kwargs)

    # 分類を持たないニュース意見の入力を生成する関数
    def args(self, cid="news-1", raw="本人の補足原文", selected="1", items=None):
        return dict(user_id="P0001", correction_id=cid, session_id="s1",
            news={"news_id": "n1", "title": "記事", "summary": "今回の話題"},
            prediction={"predicted_opinion_id": "1", "predicted_opinion_text": "AI予測"},
            response={"selected_opinion_id": selected, "selected_opinion_text": "選択した意見" if selected != "none" else "", "correction_text": raw},
            review={"user_opinion": "AIが整理した意見", "difference_reason": "AIの分析"},
            final_opinion="本人が確認した最終意見", final_reason="本人が確認した理由",
            feedback_items=[feedback()] if items is None else items, store=self.store)

    # 保存済みモックを使って実際のRAG境界を通す関数
    def rag(self):
        search = Mock(side_effect=lambda *a, **k: {"result": {"hits": [
            {"id": r["memory_id"], "fields": {"user_id": r["user_id"], "text": r["text"], **r["metadata"]}}
            for r in self.saved.values() if r["memory_type"] == k.get("memory_type")]}})
        with patch("value_rag.schema_enabled", return_value=True), patch("value_rag.search_memories", search):
            return fetch_value_rag("P0001", "今回の話題", store=self.store)

    # 種類選択なしでも意見と評価を保存してRAGで利用することを検証する関数
    def test_unclassified_ui_input_uses_explicit_news_route(self):
        args = self.args()
        persist_news_learning(**args)
        row = self.store.rows("correction_evidence", "P0001")[0]
        self.assertEqual(row["source_type"], "news")
        self.assertEqual(row["selected_type"], "unknown")
        self.assertEqual(row["final_type"], NEWS_OPINION_TYPE)
        self.assertEqual(row["input_kind"], "replacement")
        self.assertEqual(row["user_corrected_text"], "本人の補足原文")
        self.assertEqual(row["user_final_opinion"], "本人が確認した最終意見")
        self.assertEqual(row["pinecone_sync_status"], "synced")
        value = self.store.rows("individual_values", "P0001")[0]
        self.assertEqual(value["confirmation_status"], "confirmed")
        self.assertEqual(value["final_type"], NEWS_OPINION_TYPE)
        self.assertTrue(self.rag()["individual_values"])
        self.assertIn("本人が確認した最終意見", str(self.rag()["topic_memories"]))
        persist_news_learning(**args)
        self.assertEqual(len(self.saved), 2)

    # 選択だけの場合も訂正の有無を区別して本人意見を利用することを検証する関数
    def test_selection_without_free_text_is_not_filtered_out(self):
        args = self.args(raw="", items=[])
        args["final_opinion"] = args["review"]["user_opinion"]
        persist_news_learning(**args)
        row = self.store.rows("correction_evidence", "P0001")[0]
        self.assertFalse(row["has_user_correction"])
        self.assertEqual(row["user_corrected_text"], "")
        self.assertEqual(row["selected_opinion_text"], "選択した意見")
        self.assertTrue(self.rag()["topic_memories"])

    # 該当なしの原文と4択・本人の追加価値観を従来通り区別することを検証する関数
    def test_none_option_and_feedback_statuses(self):
        items = [feedback(rating, "本人による修正", i) for i, rating in enumerate(RATINGS, start=1)]
        persist_news_learning(**dict(self.args(raw="本人独自の意見", selected="none", items=items), user_added="本人が追加した基準"))
        row = self.store.rows("correction_evidence", "P0001")[0]
        self.assertEqual(row["selected_opinion_id"], "none")
        self.assertEqual(row["user_corrected_text"], "本人独自の意見")
        values = self.store.rows("individual_values", "P0001")
        self.assertEqual({r["confirmation_status"] for r in values}, {"confirmed", "confirmed_user_text", "rejected", "uncertain"})
        self.assertEqual(len(values), 5)
        self.assertEqual(len(self.rag()["individual_values"]), 3)

    # 旧unknownをニュース由来という理由だけで確認済みに昇格しないことを検証する関数
    def test_old_unknown_news_and_dialogue_remain_unknown(self):
        for source in ("news", "dialogue"):
            root = correction_record(user_id="P0001", correction_id=source, session_id="s1", source_type=source,
                context_title="旧データ", context_text="過去の文脈", original_ai_text="AI文", user_corrected_text="言い方はマイルドにする")
            self.store.stage("correction_evidence", root)
            self.store.stage("individual_values", individual_from_feedback(feedback(), root))
            self.assertFalse(allows_value_feedback(root))
        original = copy.deepcopy(self.book.sheets["correction_evidence"].data)
        self.assertEqual(self.rag()["individual_values"], [])
        self.assertEqual(self.book.sheets["correction_evidence"].data, original)
        with self.assertRaises(ValueError):
            correction_record(user_id="P0001", correction_id="spoof", session_id="s1", source_type="dialogue",
                context_title="", context_text="", original_ai_text="", user_corrected_text="", final_type=NEWS_OPINION_TYPE)
        self.assertEqual(set(CORRECTION_TYPES), {"value", "style", "content"})

    # ニュースの確認済み評価から共通候補を作り再編集後は旧根拠を止めることを検証する関数
    def test_news_common_values_and_revision_safety(self):
        for cid in ("news-1", "news-2"):
            persist_news_learning(**self.args(cid))
        candidate = generate_common_candidates("P0001", self.store, Mock(return_value=json.dumps({"candidates": [{"value_text": "共通する判断", "evidence_ids": ["news-1", "news-2"]}]})))[0]
        confirm_common_value("P0001", candidate["common_value_id"], RATINGS[0], store=self.store)
        self.assertEqual(len(confirmed_common_values("P0001", self.store)), 1)
        root = effective_corrections(self.store, "P0001")["news-1"]
        revise_correction("P0001", "news-1", "style", "柔らかい表現にする", expected_revision_id=root["revision_id"], input_form="instruction", store=self.store)
        self.assertEqual(confirmed_common_values("P0001", self.store), [])
        self.assertEqual(len(self.rag()["individual_values"]), 1)

    # ネットワークなしでニュース画面のウィジェット生成と保存を検証する関数
    def run_news_ui(self, selected, raw):
        import pages.avatar_page as page
        st = MagicMock()
        st.session_state = Session(user_id="P0001", current_session_id="s1",
            selected_news={"news_id": "n1", "title": "記事", "summary": "概要"}, summary_news_id="n1",
            opinion_candidates={"main_issue": "争点", "gradient_opinions": [f"候補{i}" for i in range(1, 8)],
                "alternative_perspectives": [{"perspective": f"視点{i}", "opinion": f"候補{i}"} for i in range(8, 11)]},
            opinion_prediction={"predicted_opinion_id": "1", "predicted_opinion_text": "候補1", "inferred_tendencies": ["価値観の仮説"], "prediction_reason": "予測理由"})
        st.columns.side_effect = lambda widths: [MagicMock() for _ in range(widths if isinstance(widths, int) else len(widths))]
        st.button.side_effect = lambda label, **kw: label.startswith(("この内容で確定して保存する", "次へ進む"))
        st.form_submit_button.return_value = True

        # ラジオの戻り値とウィジェット状態を模擬する関数
        def radio(label, options, **kwargs):
            value = selected if "none" in options else RATINGS[0]
            st.session_state[kwargs["key"]] = value
            return value

        # 自由記述と確認画面の入力を模擬する関数
        def text_area(label, **kwargs):
            value = raw if label == "選択した意見への訂正・補足、または自分の考え（任意）" else kwargs.get("value", "")
            st.session_state[kwargs["key"]] = value
            return value

        st.radio.side_effect = radio
        st.text_area.side_effect = text_area
        review = {"user_opinion": raw or "本人が選んだ意見", "difference_reason": "予測との違い"}
        with patch("experiment_usage.record_completed_usage"), patch.object(page, "get_speech_style", return_value={"preset_id": "neutral"}), patch.object(page, "render_opinion_selector", return_value=selected), patch.object(page, "is_user_mode", return_value=False), patch.object(page, "st", st), patch.object(page, "inject_custom_css"), patch.object(page, "render_common_header"), patch.object(page, "preserve_feedback_inputs"), patch.object(page, "generate_review", return_value=review) as generate, patch.object(page, "save_correction", return_value="ui-news"), patch.object(page, "save_value_feedback") as history, patch.object(page, "schema_enabled", return_value=True), patch("value_learning.ValueStore", return_value=self.store):
            page.show_avatar_page()
            generate.assert_called_once()
            self.assertEqual(generate.call_args.kwargs["selected_opinion_id"], selected)
            self.assertEqual(generate.call_args.kwargs["correction_text"], raw)
            self.assertEqual(generate.call_args.kwargs["opinion_candidates"], st.session_state.opinion_candidates)
            self.assertEqual(generate.call_args.kwargs["selected_opinion_id"], selected)
            self.assertFalse(st.text_area.call_args.kwargs.get("disabled", False))
            self.assertNotIn("final_type", st.session_state.pending_opinion_response)
            page.show_avatar_page()
            self.assertTrue(st.session_state.opinion_response["feedback_saved"])
            history.assert_called_once()
            self.assertEqual(history.call_args.kwargs["feedback_items"][0]["user_rating"], RATINGS[0])
        self.assertFalse(any(call.args[0] in ("何を訂正しますか？", "入力する文章の形式") for call in st.radio.call_args_list))
        st.error.assert_not_called()
        row = self.store.rows("correction_evidence", "P0001")[0]
        self.assertEqual(row["final_type"], NEWS_OPINION_TYPE)
        self.assertEqual(row["selected_opinion_id"], selected)
        self.assertTrue(self.rag()["individual_values"])

    # 10候補選択から確認・価値観評価・保存まで分類なしで進めることを検証する関数
    def test_ui_select_opinion_without_classification(self):
        self.run_news_ui("1", "")

    # 該当なしと自由記述から確認・保存まで分類なしで進めることを検証する関数
    def test_ui_none_option_with_free_text(self):
        self.run_news_ui("none", "本人独自の自由記述")


if __name__ == "__main__":
    unittest.main()
