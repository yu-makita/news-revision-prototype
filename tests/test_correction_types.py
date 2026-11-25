"""種類選択・追記編集・現在版RAGのモックテスト。分類APIは使用しない。"""
import copy
import json
import re
import socket
import unittest
from unittest.mock import Mock, MagicMock, patch

from test_value_pipeline import FakeSheet, FakeSpreadsheet, evidence, feedback
from correction_types import (effective_corrections, revise_correction, initial_revision_id,
    correction_type, input_kind, effective_message_text)
from value_models import correction_record, individual_from_feedback, RATINGS
from value_store import ValueStore, HEADERS, LEGACY_HEADERS, setup_value_sheets
from value_learning import persist_learning, persist_news_learning, collect_common_evidence, generate_common_candidates, confirm_common_value, confirmed_common_values
from value_rag import fetch_value_rag


class Session(dict):
    # Streamlitと同じ属性アクセスを模擬する関数
    def __getattr__(self, name):
        return self[name]

    # Streamlitと同じ属性設定を模擬する関数
    def __setattr__(self, name, value):
        self[name] = value


class PartialSheet(FakeSheet):
    # 列を保持したシートを作る関数
    def __init__(self, headers):
        super().__init__(headers)
        self.col_count = len(headers)

    # 既存セルを保って末尾列を拡張する関数
    def resize(self, cols):
        self.col_count = cols

    # 任意の列からの更新を模擬する関数
    def update(self, range_name, values, **kwargs):
        match = re.match(r"([A-Z]+)([0-9]+)", range_name)
        column = 0
        for char in match.group(1):
            column = column * 26 + ord(char) - 64
        index = int(match.group(2)) - 1
        while len(self.data) <= index:
            self.data.append([])
        row = self.data[index]
        while len(row) < column - 1 + len(values[0]):
            row.append("")
        row[column-1:column-1+len(values[0])] = values[0]


class CorrectionTypeTests(unittest.TestCase):
    # 外部接続と分類LLMを禁止して保存先モックを用意する関数
    def setUp(self):
        for target in ("socket.socket.connect", "socket.getaddrinfo", "database.get_spreadsheet", "llm.call_llm"):
            guard = patch(target, side_effect=AssertionError("external call forbidden"))
            guard.start()
            self.addCleanup(guard.stop)
        self.book = FakeSpreadsheet()
        setup_value_sheets(self.book, apply=True)
        self.store = ValueStore(self.book)
        self.saved = {}
        save = patch("pinecone_client.save_memory", side_effect=self.save_memory)
        save.start()
        self.addCleanup(save.stop)

    # 外部保存の代わりにユーザーとIDをキーに記録する関数
    def save_memory(self, **kwargs):
        self.saved[(kwargs["user_id"], kwargs["memory_id"])] = copy.deepcopy(kwargs)

    # 型を明示した訂正原本を作る関数
    def root(self, kind="value", cid="c1", text="本人の訂正原文", form="replacement"):
        return correction_record(user_id="P0001", correction_id=cid, session_id="s1", source_type="dialogue",
            msg_id="msg_1", context_title="話題"+cid, context_text="対話の文脈", original_ai_text="AIの元発言",
            user_corrected_text=text, selected_type=kind, final_type=kind, input_kind=form, has_user_correction=True)

    # 保存済みメモリのモック検索を現在版RAGへ渡す関数
    def rag(self, extra=()):
        records = list(self.saved.values()) + list(extra)
        search = Mock(side_effect=lambda *a, **k: {"result": {"hits": [
            {"id": r["memory_id"], "fields": {"user_id": r["user_id"], "text": r["text"], **r["metadata"]}}
            for r in records if r["memory_type"] == k.get("memory_type")]}})
        with patch("value_rag.schema_enabled", return_value=True), patch("value_rag.search_memories", search):
            return fetch_value_rag("P0001", "話題", store=self.store)

    # 3種類の原文を保存しvalue以外の個別価値観を作らないことを検証する関数
    def test_three_types_preserve_original_and_route(self):
        for kind in ("value", "style", "content"):
            row = self.root(kind, cid=kind, text="原文-"+kind)
            persist_learning(row, [feedback()], "本人が追加した基準", self.store)
        self.assertEqual(len(self.store.rows("correction_evidence", "P0001")), 3)
        values = self.store.rows("individual_values", "P0001")
        self.assertEqual(len(values), 2)
        self.assertEqual({r["correction_id"] for r in values}, {"value"})
        for row in self.store.rows("correction_evidence", "P0001"):
            self.assertEqual(row["user_corrected_text"], "原文-"+row["final_type"])
            self.assertEqual(row["selected_type"], row["final_type"])
        rag = self.rag()
        self.assertNotIn("原文-style", str(rag["individual_values"]))
        self.assertIn("原文-style", str(rag["style_instructions"]))
        self.assertIn("原文-content", str(rag["topic_memories"]))

    # 種類のない旧データをvalueへ推測しないことを検証する関数
    def test_unknown_is_not_a_value(self):
        row = self.root()
        for key in ("selected_type", "final_type", "revision_id", "input_kind", "updated_at"):
            row.pop(key, None)
        self.store.stage("correction_evidence", row)
        old_value = individual_from_feedback(feedback(RATINGS[1], "言い方はマイルドにする"), row)
        self.store.stage("individual_values", old_value)
        before = copy.deepcopy(self.book.sheets["individual_values"].data)
        self.assertEqual(effective_corrections(self.store, "P0001")["c1"]["final_type"], "unknown")
        self.assertEqual(collect_common_evidence(self.store, "P0001"), {})
        self.assertEqual(self.rag()["individual_values"], [])
        self.assertEqual(self.book.sheets["individual_values"].data, before)

    # 保存済み編集UIが現在版とキャッシュ更新を反映することを検証する関数
    def test_saved_editor_ui_records_revision(self):
        import pages.correction_ui as ui
        row = self.root()
        persist_learning(row, [], store=self.store)
        st = MagicMock()
        st.session_state = Session()
        st.selectbox.return_value = "c1"
        st.radio.side_effect = ["style", "instruction"]
        st.text_area.return_value = "マイルドな口調にする"
        st.button.return_value = True
        with patch.object(ui, "st", st), patch.object(ui, "schema_enabled", return_value=True), patch.object(ui, "ValueStore", return_value=self.store):
            ui.render_correction_editor("P0001")
        self.assertEqual(st.session_state.dlg_persona_refresh_user, "P0001")
        self.assertEqual(effective_corrections(self.store, "P0001")["c1"]["final_type"], "style")
        st.success.assert_called_once()

    # 移行済み5原本と8個別価値観を保持したまま一件を再分類することを検証する関数
    def test_migrated_five_and_eight_rows_are_preserved(self):
        for index in range(5):
            row = self.root(cid=f"old{index}")
            row["selected_type"] = row["final_type"] = "unknown"
            stored = self.store.stage("correction_evidence", row)
            self.store.put("correction_evidence", dict(stored, pinecone_sync_status="synced"), mutable=True)
            for number in range(2 if index < 3 else 1):
                item = dict(feedback(RATINGS[1], "言い方はマイルドにする", number+1))
                self.store.stage("individual_values", individual_from_feedback(item, row))
        old_roots = copy.deepcopy(self.book.sheets["correction_evidence"].data)
        old_values = copy.deepcopy(self.book.sheets["individual_values"].data)
        self.assertEqual(len(old_roots)-1, 5)
        self.assertEqual(len(old_values)-1, 8)
        root = effective_corrections(self.store, "P0001")["old0"]
        revise_correction("P0001", "old0", "style", "言い方はマイルドにする", expected_revision_id=root["revision_id"], input_form="instruction", store=self.store)
        self.assertEqual(self.book.sheets["correction_evidence"].data, old_roots)
        self.assertEqual(self.book.sheets["individual_values"].data, old_values)
        self.assertEqual(self.rag()["individual_values"], [])

    # valueだけを既存の構造化分析に一度渡すことを検証する関数
    def test_only_value_uses_existing_analysis(self):
        import dialogue_generator as generator
        messages = [{"msg_id": f"m{i}", "speaker_id": "P0001", "content": f"元{i}"} for i in range(3)]
        corrections = [{"msg_id": f"m{i}", "final_type": kind, "correction_text": f"訂正{i}"} for i, kind in enumerate(("style", "value", "content"))]
        output = {"results": [{"msg_id": "m1", "original_text": "元1", "corrected_text": "訂正1", "difference_reason": "判断基準の相違", "inferred_tendencies": ["本人の判断基準仮説"]}]}
        with patch.object(generator, "call_llm", return_value=json.dumps(output)) as llm:
            result = generator.analyze_dialogue_corrections({}, messages, corrections, current_user_id="P0001")
        self.assertEqual(result[0]["msg_id"], "m1")
        self.assertEqual(llm.call_count, 1)
        ids = llm.call_args.kwargs["json_schema"]["properties"]["results"]["items"]["properties"]["msg_id"]["enum"]
        self.assertEqual(ids, ["m1"])

    # 保存前の種類変更でも最初の選択を残すことを検証する関数
    def test_selector_retains_first_selection(self):
        import pages.correction_ui as ui
        st = MagicMock()
        st.session_state = Session()
        st.radio.side_effect = ["value", "replacement", "style", "instruction"]
        with patch.object(ui, "st", st):
            first = ui.render_type_selector("draft")
            changed = ui.render_type_selector("draft")
        self.assertEqual(first["selected_type"], "value")
        self.assertEqual(changed, {"selected_type": "value", "final_type": "style", "input_kind": "instruction"})

    # 保存後の再分類で元の行と旧個別価値観を保持することを検証する関数
    def test_revision_preserves_root_and_invalidates_old_values(self):
        row = self.root()
        persist_learning(row, [feedback()], store=self.store)
        original = copy.deepcopy(self.book.sheets["correction_evidence"].data)
        old_values = copy.deepcopy(self.book.sheets["individual_values"].data)
        result = revise_correction("P0001", "c1", "style", "もっと柔らかくして", expected_revision_id=row["revision_id"], input_form="instruction", store=self.store)
        current = effective_corrections(self.store, "P0001")["c1"]
        self.assertEqual(current["selected_type"], "value")
        self.assertEqual(current["final_type"], "style")
        self.assertEqual(current["original_ai_text"], "AIの元発言")
        self.assertEqual(current["created_at"], row["created_at"])
        self.assertEqual(current["revision_id"], result["revision_id"])
        self.assertEqual(self.book.sheets["correction_evidence"].data, original)
        self.assertEqual(self.book.sheets["individual_values"].data, old_values)
        self.assertEqual(self.rag()["individual_values"], [])
        self.assertIn("もっと柔らかくして", str(self.rag()["style_instructions"]))

    # styleからcontentへの再編集を具体的な意見だけに反映することを検証する関数
    def test_style_to_content_changes_current_rag(self):
        row = self.root("style", form="instruction")
        persist_learning(row, [], store=self.store)
        revise_correction("P0001", "c1", "content", "私の経験では違います", expected_revision_id=row["revision_id"], store=self.store)
        rag = self.rag()
        self.assertEqual(rag["style_instructions"], [])
        self.assertEqual(rag["individual_values"], [])
        self.assertIn("私の経験では違います", str(rag["topic_memories"]))

    # valueへ変更しただけで旧仮説を自動確認せず本人原文を別途確認することを検証する関数
    def test_reclassified_value_requires_explicit_raw_confirmation(self):
        row = self.root("content")
        persist_learning(row, [], store=self.store)
        result = revise_correction("P0001", "c1", "value", "自律性を優先する", expected_revision_id=row["revision_id"], store=self.store)
        self.assertEqual(self.store.rows("individual_values", "P0001"), [])
        revise_correction("P0001", "c1", "value", "自律性を優先する", expected_revision_id=result["revision_id"], confirmed_value=True, store=self.store)
        values = self.store.rows("individual_values", "P0001")
        self.assertEqual(len(values), 1)
        self.assertEqual(values[0]["value_text"], "自律性を優先する")
        self.assertIn("自律性を優先する", str(self.rag()["individual_values"]))

    # 同じ編集の再試行と連打で履歴・検索レコードを重複させないことを検証する関数
    def test_edit_retry_is_idempotent(self):
        row = self.root("content")
        persist_learning(row, [], store=self.store)
        args = dict(user_id="P0001", correction_id="c1", final_type="value", corrected_text="主体性が大切", expected_revision_id=row["revision_id"], confirmed_value=True, store=self.store)
        result = revise_correction(**args)
        revise_correction(**args)
        revise_correction(**dict(args, expected_revision_id=result["revision_id"]))
        self.assertEqual(len(self.store.rows("correction_revisions", "P0001")), 1)
        self.assertEqual(len(self.store.rows("individual_values", "P0001")), 1)

    # 別ユーザーの訂正を編集できないことを検証する関数
    def test_cross_user_edit_is_rejected(self):
        row = self.root()
        persist_learning(row, [], store=self.store)
        with self.assertRaises(ValueError):
            revise_correction("P0002", "c1", "style", "柔らかく", expected_revision_id=row["revision_id"], store=self.store)
        self.assertEqual(self.store.rows("correction_revisions", "P0001"), [])

    # 古い版を使った異なる編集を拒否することを検証する関数
    def test_conflicting_revision_is_rejected(self):
        row = self.root()
        persist_learning(row, [], store=self.store)
        revise_correction("P0001", "c1", "style", "柔らかく", expected_revision_id=row["revision_id"], store=self.store)
        with self.assertRaises(ValueError):
            revise_correction("P0001", "c1", "content", "別の原文", expected_revision_id=row["revision_id"], store=self.store)
        self.assertEqual(len(self.store.rows("correction_revisions", "P0001")), 1)

    # 同期失敗の直後から旧分類を止めて再試行できることを検証する関数
    def test_failed_sync_blocks_old_classification_immediately(self):
        row = self.root()
        persist_learning(row, [feedback()], store=self.store)
        args = dict(user_id="P0001", correction_id="c1", final_type="style", corrected_text="マイルドな表現に", expected_revision_id=row["revision_id"], input_form="instruction", store=self.store)
        with patch("pinecone_client.save_memory", side_effect=RuntimeError("mock failure")):
            result = revise_correction(**args)
        self.assertGreater(result["sync"]["failed"], 0)
        self.assertEqual(self.rag()["individual_values"], [])
        self.assertEqual(self.rag()["topic_memories"], [])
        result = revise_correction(**args)
        self.assertEqual(result["sync"]["failed"], 0)
        self.assertEqual(len(self.store.rows("correction_revisions", "P0001")), 1)
        self.assertIn("マイルドな表現に", str(self.rag()["style_instructions"]))

    # 履歴の保存前に失敗したときは現在版を変更しないことを検証する関数
    def test_revision_sheet_failure_preserves_current(self):
        row = self.root()
        persist_learning(row, [feedback()], store=self.store)
        self.book.sheets["correction_revisions"].fail_append = True
        with self.assertRaises(RuntimeError):
            revise_correction("P0001", "c1", "style", "柔らかく", expected_revision_id=row["revision_id"], store=self.store)
        self.assertEqual(effective_corrections(self.store, "P0001")["c1"]["revision_id"], row["revision_id"])
        self.assertTrue(self.rag()["individual_values"])

    # 再分類や本文変更後は以前の共通価値観も使用しないことを検証する関数
    def test_common_values_invalidate_when_evidence_changes(self):
        first = self.root()
        persist_learning(first, [feedback()], store=self.store)
        persist_learning(self.root(cid="c2"), [feedback()], store=self.store)
        candidate = generate_common_candidates("P0001", self.store, Mock(return_value=json.dumps({"candidates": [{"value_text": "本人の共通判断", "evidence_ids": ["c1", "c2"]}]})))[0]
        confirm_common_value("P0001", candidate["common_value_id"], RATINGS[0], store=self.store)
        self.assertEqual(len(confirmed_common_values("P0001", self.store)), 1)
        revise_correction("P0001", "c1", "content", "具体的事実です", expected_revision_id=first["revision_id"], store=self.store)
        self.assertEqual(confirmed_common_values("P0001", self.store), [])
        self.assertEqual(len(self.store.rows("common_values", "P0001")), 1)
        with self.assertRaises(ValueError):
            confirm_common_value("P0001", candidate["common_value_id"], RATINGS[0], store=self.store)

    # style指示を会話履歴の実発言へ挿入しないことを検証する関数
    def test_style_instruction_is_not_a_spoken_message(self):
        import dialogue_generator as generator
        message = {"speaker_id": "P0001", "content": "元の発言", "is_corrected": True,
            "correction_text": "もっと柔らかい話し方にして", "final_type": "style", "input_kind": "instruction"}
        correction = dict(message, msg_id="msg_1")
        with patch.object(generator, "call_llm", return_value="柔らかくした次の発言") as llm:
            generator.generate_dialogue_turn("P0001", {"profile": {}}, {"type": "free", "text": "話題"}, [message], [correction])
        self.assertEqual(llm.call_count, 1)
        prompt = llm.call_args.kwargs["prompt"]
        history = prompt.split("【直前までの対話履歴（訂正済みの発言は訂正後の内容を反映）】")[1].split("【発言者の区別")[0]
        self.assertIn("元の発言", history)
        self.assertNotIn("もっと柔らかい話し方にして", history)
        self.assertIn("もっと柔らかい話し方にして", prompt)
        self.assertEqual(effective_message_text(dict(message, input_kind="replacement")), message["correction_text"])

    # 相手の次の発言でも内容訂正を注記として読み実発言と混同しないことを検証する関数
    def test_partner_sees_content_instruction_as_annotation(self):
        import dialogue_generator as generator
        message = {"speaker_id": "P0001", "content": "AIが誤った事実", "is_corrected": True,
            "correction_text": "その出来事は昨年ではなく今年です", "final_type": "content", "input_kind": "instruction"}
        with patch.object(generator, "call_llm", return_value="訂正を踏まえた応答") as llm:
            generator.generate_dialogue_turn("P0002", {"profile": {}}, {"type": "free", "text": "話題"}, [message], [])
        prompt = llm.call_args.kwargs["prompt"]
        self.assertIn("その出来事は昨年ではなく今年です", prompt)
        history = prompt.split("【直前までの対話履歴（訂正済みの発言は訂正後の内容を反映）】")[1].split("【発言者の区別")[0]
        self.assertNotIn("その出来事は昨年ではなく今年です", history)
        self.assertEqual(llm.call_count, 1)

    # styleとcontentだけの終了では価値観分析APIを呼ばないことを検証する関数
    def test_non_value_dialogue_skips_analysis_api(self):
        import dialogue_generator as generator
        messages = [{"msg_id": "m1", "speaker_id": "P0001", "content": "元1"}, {"msg_id": "m2", "speaker_id": "P0001", "content": "元2"}]
        corrections = [{"msg_id": "m1", "final_type": "style", "correction_text": "柔らかく"}, {"msg_id": "m2", "final_type": "content", "correction_text": "事実を訂正"}]
        with patch.object(generator, "call_llm") as llm:
            self.assertEqual(generator.analyze_dialogue_corrections({}, messages, corrections, current_user_id="P0001"), [])
        llm.assert_not_called()

    # 最後の再訂正がstyleなら以前のvalueを分析しないことを検証する関数
    def test_latest_type_controls_analysis(self):
        import dialogue_generator as generator
        corrections = [{"msg_id": "m1", "final_type": "value", "correction_text": "基準"}, {"msg_id": "m1", "final_type": "style", "correction_text": "柔らかく"}]
        with patch.object(generator, "call_llm") as llm:
            self.assertEqual(generator.analyze_dialogue_corrections({}, [{"msg_id": "m1", "speaker_id": "P0001", "content": "元"}], corrections, current_user_id="P0001"), [])
        llm.assert_not_called()

    # styleとcontentの訂正も対話の保存処理へ通ることを検証する関数
    def test_non_value_dialogue_saves_without_feedback(self):
        import dialogue_data_interface as interface
        for kind in ("style", "content"):
            with patch.object(interface, "schema_enabled", return_value=True), patch("value_learning.ValueStore", return_value=self.store), patch.object(interface, "save_value_feedback") as feedback_save:
                interface.save_dialogue_session_result("session-"+kind, "P0001", "P0002", {"type": "free", "text": "話題"},
                    [{"msg_id": "m1", "speaker_id": "P0001", "content": "元発言"}],
                    [{"msg_id": "m1", "selected_type": kind, "final_type": kind, "correction_text": "訂正原文", "input_kind": "instruction"}], [])
            feedback_save.assert_not_called()
        self.assertEqual(len(self.store.rows("correction_evidence", "P0001")), 2)
        self.assertEqual(self.store.rows("individual_values", "P0001"), [])

    # 旧列順と既存行を変更せず末尾列だけを追加することを検証する関数
    def test_setup_appends_headers_only(self):
        book = FakeSpreadsheet()
        for name, headers in LEGACY_HEADERS.items():
            book.sheets[name] = PartialSheet(headers)
        row = self.root()
        old = [row.get(h, "") for h in LEGACY_HEADERS["correction_evidence"]]
        book.sheets["correction_evidence"].append_row(old)
        before = copy.deepcopy(book.sheets["correction_evidence"].data)
        plan = setup_value_sheets(book)
        self.assertEqual(book.sheets["correction_evidence"].data, before)
        self.assertTrue(any(p["action"] == "append_headers" for p in plan))
        setup_value_sheets(book, apply=True)
        sheet = book.sheets["correction_evidence"]
        self.assertEqual(sheet.data[0][:len(LEGACY_HEADERS["correction_evidence"])], LEGACY_HEADERS["correction_evidence"])
        self.assertEqual(sheet.data[1], old)
        self.assertEqual(effective_corrections(ValueStore(book), "P0001")["c1"]["final_type"], "unknown")

    # 旧設定で種類情報を黙って捨てて保存しないことを検証する関数
    def test_typed_save_requires_schema_enabled(self):
        import dialogue_data_interface as interface
        with patch.object(interface, "schema_enabled", return_value=False), patch.object(interface, "save_memory") as memory, patch.object(interface, "save_value_feedback") as history:
            with self.assertRaises(ValueError):
                interface.save_dialogue_session_result("s1", "P0001", "P0002", {}, [], [{"msg_id": "m1", "final_type": "style", "correction_text": "柔らかく"}], [])
        memory.assert_not_called()
        history.assert_not_called()

    # ニュース意見経路は過去UIの分類状態を受け継がないことを検証する関数
    def test_news_opinion_ignores_obsolete_classification(self):
        for kind in ("style", "content"):
            persist_news_learning(user_id="P0001", correction_id=kind, session_id="s1", news={"news_id": "n1", "title": "記事"}, prediction={"predicted_opinion_id": "1", "predicted_opinion_text": "AI文"},
                response={"selected_opinion_id": "1", "selected_opinion_text": "本人選択", "correction_text": "本人の指示", "selected_type": kind, "final_type": kind, "input_kind": "instruction"},
                review={"user_opinion": "本人選択", "difference_reason": ""}, final_opinion="本人選択", final_reason="", feedback_items=[feedback()], user_added="旧入力が残っていても使わない", store=self.store)
        self.assertEqual(len(self.store.rows("individual_values", "P0001")), 4)
        self.assertEqual({r["final_type"] for r in self.store.rows("correction_evidence", "P0001")}, {"news_opinion"})
        self.assertEqual(len(self.store.rows("correction_evidence", "P0001")), 2)

    # 移行で種類を推定せずunknownのまま原文を保持することを検証する関数
    def test_migration_does_not_classify_style_text(self):
        from value_migration import plan_migration
        plan = plan_migration("P0001", [{"user_id": "P0001", "correction_id": "c1", "correction_text": "言い方はマイルドにする"}], [], [])
        row = plan["corrections"][0]
        self.assertEqual(row["final_type"], "unknown")
        self.assertEqual(row["selected_type"], "unknown")
        self.assertEqual(row["user_corrected_text"], "言い方はマイルドにする")

    # 旧価値観を削除せず本人がstyleへ再分類できることを検証する関数
    def test_reclassify_existing_mild_style_without_rewriting_individual(self):
        row = self.root()
        row["selected_type"] = row["final_type"] = "unknown"
        self.store.stage("correction_evidence", row)
        old = individual_from_feedback(feedback(RATINGS[1], "言い方はマイルドにする"), row)
        self.store.stage("individual_values", old)
        before = copy.deepcopy(self.book.sheets["individual_values"].data)
        revise_correction("P0001", "c1", "style", "言い方はマイルドにする", expected_revision_id=row["revision_id"], input_form="instruction", store=self.store)
        self.assertEqual(self.book.sheets["individual_values"].data, before)
        self.assertEqual(self.rag()["individual_values"], [])
        self.assertIn("言い方はマイルドにする", str(self.rag()["style_instructions"]))


if __name__ == "__main__":
    unittest.main()
