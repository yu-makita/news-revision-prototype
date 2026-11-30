"""ネットワークを禁止した原本・価値観・RAG・移行のモックテスト。"""
import ast
import copy
import json
import socket
import unittest
from pathlib import Path
from unittest.mock import patch, Mock, MagicMock

from gspread.exceptions import WorksheetNotFound
from value_models import (RATINGS, correction_record, individual_from_feedback, rating_code, searchable_text)
from value_store import HEADERS, ValueStore, setup_value_sheets
from value_learning import (persist_learning, persist_news_learning, generate_common_candidates,
                            confirm_common_value, confirmed_common_values)
from value_migration import plan_migration, run_migration


class FakeSheet:
    # メモリ上だけでシートを初期化する関数
    def __init__(self, headers=()):
        self.data = [list(headers)] if headers else []
        self.fail_append = False
        self.fail_update = False

    # 見出しを取得する関数
    def row_values(self, number):
        return self.data[number-1] if len(self.data) >= number else []

    # 指定列を取得する関数
    def col_values(self, column):
        return [str(row[column-1]) if len(row) >= column else "" for row in self.data]

    # 全セルを取得する関数
    def get_all_values(self):
        return copy.deepcopy(self.data)

    # 行を辞書として取得する関数
    def get_all_records(self):
        return [dict(zip(self.data[0], r)) for r in self.data[1:]] if self.data else []

    # 行を追記する関数
    def append_row(self, row, **kwargs):
        if self.fail_append:
            raise RuntimeError("mock Sheets append failure")
        self.data.append(list(row))

    # 複数行を追記する関数
    def append_rows(self, rows, **kwargs):
        for row in rows:
            self.append_row(row, **kwargs)

    # 行を更新する関数
    def update(self, range_name, values, **kwargs):
        if self.fail_update:
            raise RuntimeError("mock Sheets update failure")
        number = int(range_name[1:].split(":")[0])
        while len(self.data) < number:
            self.data.append([])
        self.data[number-1] = list(values[0])


class FakeSpreadsheet:
    # 外部通信のないスプレッドシートを生成する関数
    def __init__(self):
        self.sheets = {}

    # 指定名のシートを取得する関数
    def worksheet(self, name):
        if name not in self.sheets:
            raise WorksheetNotFound(name)
        return self.sheets[name]

    # シートを追加する関数
    def add_worksheet(self, title, **kwargs):
        self.sheets[title] = FakeSheet()
        return self.sheets[title]


# 本人の訂正原本のテストデータを作成する関数
def evidence(cid="c1", uid="P0001", source="news"):
    return correction_record(user_id=uid, correction_id=cid, source_type=source,
        session_id="s1", context_title="教育の状況" + cid, context_text="学校での技術利用",
        original_ai_text="効率を最優先", user_corrected_text="私は本人の自律性を優先する。",
        user_reason="", has_user_correction=True, selected_type="value", final_type="value")


# 価値観評価のテストデータを作成する関数
def feedback(rating=RATINGS[0], text="", index=1):
    return {"hypothesis_index": index, "ai_hypothesis": "自律性を重視する", "user_rating": rating, "user_correction": text}


class ValuePipelineTests(unittest.TestCase):
    # 外部通信を禁止して新規シートのモックを準備する関数
    def setUp(self):
        self.network = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.spreadsheet = FakeSpreadsheet()
        setup_value_sheets(self.spreadsheet, apply=True)
        self.store = ValueStore(self.spreadsheet)
        self.saved = {}
        self.save_patch = patch("pinecone_client.save_memory", side_effect=self.save_memory)
        self.save_patch.start()
        self.addCleanup(self.save_patch.stop)

    # NamespaceとIDをキーにPinecone保存を模擬する関数
    def save_memory(self, **kwargs):
        self.saved[(kwargs["user_id"], kwargs["memory_id"])] = copy.deepcopy(kwargs)

    # 既存8列の保存でも旧IDと原本を維持することを検証する関数
    def test_existing_feedback_sheet_idempotence(self):
        import database
        sheet = FakeSheet(["feedback_id", "correction_id", "user_id", "hypothesis_index", "ai_hypothesis", "user_rating", "user_correction", "created_at"])
        self.spreadsheet.sheets["value_feedback"] = sheet
        sheet.append_row(["old-uuid4", "c1", "P0001", 1, "自律性を重視する", RATINGS[0], "", "2025-01-01"])
        with patch.object(database, "get_spreadsheet", return_value=self.spreadsheet):
            database.save_value_feedback("c1", "P0001", [feedback()])
            self.assertEqual(len(sheet.data), 2)
            with self.assertRaises(ValueError):
                database.save_value_feedback("c1", "P0001", [feedback(RATINGS[1], "別内容")])
            database.save_value_feedback("c1", "P0001", [{"hypothesis_index": 0, "ai_hypothesis": "", "user_rating": "", "user_correction": "本人の追加"}])
        self.assertEqual(len(sheet.data), 3)
        self.assertEqual(sheet.data[1][0], "old-uuid4")

    # 既存16列の回答IDを異なる原文で再使用できないことを検証する関数
    def test_existing_news_correction_conflict(self):
        import database
        self.spreadsheet.sheets["corrections"] = FakeSheet(["correction_id"] + [f"c{i}" for i in range(15)])
        args = dict(session_id="s1", user_id="P0001", news_id="n1", opinion_candidates={}, prediction={"predicted_opinion_id": "1", "predicted_opinion_text": "AI"}, selected_opinion_id="1", selected_opinion_text="選択", correction_text="原文", ai_generated_opinion="整理文", user_final_opinion="最終", ai_difference_reason="AI理由", user_final_difference_reason="")
        with patch.object(database, "get_spreadsheet", return_value=self.spreadsheet):
            cid = database.save_correction(**args)
            self.assertEqual(database.save_correction(**args), cid)
            with self.assertRaises(ValueError):
                database.save_correction(**dict(args, user_final_opinion="別内容"))
        self.assertEqual(len(self.spreadsheet.sheets["corrections"].data), 2)

    # 共通価値観の画面から独立評価を保存できることを検証する関数
    def test_common_confirmation_ui_mock(self):
        import pages.value_review as ui
        for cid in ("c1", "c2"):
            persist_learning(evidence(cid), [feedback()], store=self.store)
        row = generate_common_candidates("P0001", self.store, Mock(return_value=json.dumps({"candidates": [{"value_text": "教育で主体性を重視", "evidence_ids": ["c1", "c2"]}]})))[0]
        st = MagicMock()
        st.session_state = {}
        st.radio.return_value = RATINGS[0]
        st.button.side_effect = [False, True, False]
        with patch.object(ui, "is_user_mode", return_value=False), patch.object(ui, "st", st), patch.object(ui, "schema_enabled", return_value=True), patch.object(ui, "ValueStore", return_value=self.store):
            ui.render_common_value_review("P0001")
        self.assertEqual(confirmed_common_values("P0001", self.store)[0]["common_value_id"], row["common_value_id"])
        st.success.assert_called_once()

    # 実際のSheetsの真偽値表記でも再試行できることを検証する関数
    def test_sheets_boolean_format_retry(self):
        persist_learning(evidence(), [feedback()], store=self.store)
        sheet = self.spreadsheet.worksheet("correction_evidence")
        column = HEADERS["correction_evidence"].index("has_user_correction")
        sheet.data[1][column] = "TRUE"
        persist_learning(evidence(), [feedback()], store=self.store)
        self.assertEqual(len(sheet.data), 2)

    # 旧形式のフィードバックIDと原本をそのまま引き継ぐことを検証する関数
    def test_legacy_feedback_id_link(self):
        self.spreadsheet.sheets["value_feedback"] = FakeSheet(["feedback_id", "correction_id", "user_id", "hypothesis_index", "ai_hypothesis", "user_rating", "user_correction", "created_at"])
        self.spreadsheet.sheets["value_feedback"].append_row(["old-uuid4", "c1", "P0001", 1, "自律性を重視する", RATINGS[0], "", "2025-01-01"])
        persist_learning(evidence(), [feedback()], store=self.store)
        self.assertEqual(self.store.rows("individual_values", "P0001")[0]["feedback_id"], "old-uuid4")
        with self.assertRaises(ValueError):
            persist_learning(evidence(), [feedback(RATINGS[1], "異なる内容")], store=self.store)

    # セットアップのdry-runと既存見出しの保護を検証する関数
    def test_setup_dry_run_and_header_protection(self):
        empty = FakeSpreadsheet()
        self.assertEqual(len(setup_value_sheets(empty)), 5)
        self.assertEqual(empty.sheets, {})
        sheet = self.spreadsheet.worksheet("individual_values")
        sheet.data[0][0] = "wrong"
        with self.assertRaises(ValueError):
            setup_value_sheets(self.spreadsheet, apply=True)
        self.assertEqual(sheet.data[0][0], "wrong")

    # 4択と本人の追加価値観を区別して検索本文を検証する関数
    def test_four_ratings_and_user_added(self):
        expected = ["confirmed", "confirmed_user_text", "rejected", "uncertain"]
        for index, (rating, status) in enumerate(zip(RATINGS, expected), start=1):
            item = individual_from_feedback(feedback(rating, "本人の修正原文", index), evidence())
            self.assertEqual(item["confirmation_status"], status)
            self.assertEqual(item["condition_text"], "")
            if status in ("rejected", "uncertain"):
                with self.assertRaises(ValueError):
                    searchable_text(item, "individual_values")
            elif rating == RATINGS[1]:
                self.assertEqual(item["value_text"], "本人の修正原文")
                self.assertNotIn("自律性を重視する", searchable_text(item, "individual_values"))
        added = individual_from_feedback({"hypothesis_index": 0, "ai_hypothesis": "", "user_rating": "", "user_correction": "本人の追加"}, evidence())
        self.assertEqual(added["value_text"], "本人の追加")
        self.assertEqual(added["value_origin"], "user_added")
        self.assertEqual(rating_code(" 合っている "), "supported")

    # ニュースの原文・選択・AI整理文を別々に保存することを検証する関数
    def test_news_original_and_selection(self):
        args = dict(user_id="P0001", correction_id="news1", session_id="s1",
            news={"news_id": "n1", "title": "記事", "summary": "概要"},
            prediction={"predicted_opinion_id": "1", "predicted_opinion_text": "AI予測"},
            response={"selected_opinion_id": "2", "selected_opinion_text": "選択肢", "correction_text": "本人の原文", "selected_type": "value", "final_type": "value"},
            review={"user_opinion": "AIによる統合文", "difference_reason": "AI理由"},
            final_opinion="本人が確認した文章", final_reason="AI理由", feedback_items=[feedback()],
            user_added="本人の追加", store=self.store)
        persist_news_learning(**args)
        row = self.store.rows("correction_evidence", "P0001")[0]
        self.assertEqual(row["user_corrected_text"], "本人の原文")
        self.assertEqual(row["original_ai_text"], "AI予測")
        self.assertEqual(row["user_final_opinion"], "本人が確認した文章")
        self.assertEqual(row["user_reason"], "")
        self.assertTrue(row["has_user_correction"])
        self.assertEqual(len(self.store.rows("individual_values", "P0001")), 2)
        args.update(correction_id="news2", response={"selected_opinion_id": "1", "selected_opinion_text": "選択肢", "correction_text": "", "selected_type": "value", "final_type": "value"}, final_opinion="AIによる統合文")
        persist_news_learning(**args)
        row = self.store.rows("correction_evidence", "P0001")[1]
        self.assertFalse(row["has_user_correction"])
        self.assertTrue(row["prediction_matched"])
        self.assertEqual(row["user_corrected_text"], "")

    # 再試行の固定IDと原本不一致の拒否を検証する関数
    def test_idempotent_and_conflicting_retry(self):
        row = evidence()
        persist_learning(row, [feedback()], store=self.store)
        persist_learning(evidence(), [feedback()], store=self.store)
        self.assertEqual(len(self.saved), 2)
        self.assertEqual(len(self.store.rows("correction_evidence", "P0001")), 1)
        self.assertEqual(len(self.store.rows("individual_values", "P0001")), 1)
        changed = dict(row, user_corrected_text="変更された原文")
        with self.assertRaises(ValueError):
            persist_learning(changed, [feedback()], store=self.store)

    # Pinecone失敗後に原本を維持して別プロセス相当の再同期ができることを検証する関数
    def test_pinecone_failure_recovery(self):
        with patch("pinecone_client.save_memory", side_effect=RuntimeError("mock Pinecone failure")):
            with self.assertRaises(RuntimeError):
                persist_learning(evidence(), [feedback()], store=self.store)
        self.assertEqual(self.store.rows("correction_evidence", "P0001")[0]["pinecone_sync_status"], "failed")
        fresh_store = ValueStore(self.spreadsheet)
        report = fresh_store.sync("P0001")
        self.assertEqual(report["synced"], 2)
        self.assertEqual(len(self.saved), 2)

    # Sheets保存失敗時にPineconeへ書き込まないことを検証する関数
    def test_sheets_failure_prevents_pinecone(self):
        self.spreadsheet.worksheet("individual_values").fail_append = True
        with self.assertRaises(RuntimeError):
            persist_learning(evidence(), [feedback()], store=self.store)
        self.assertEqual(self.saved, {})
        self.spreadsheet.worksheet("individual_values").fail_append = False
        persist_learning(evidence(), [feedback()], store=self.store)
        self.assertEqual(len(self.saved), 2)

    # 候補の複数根拠と本人による独立した確認を検証する関数
    def test_common_requires_multiple_corrections_and_confirmation(self):
        persist_learning(evidence(), [feedback()], store=self.store)
        llm = Mock()
        self.assertEqual(generate_common_candidates("P0001", self.store, llm), [])
        llm.assert_not_called()
        persist_learning(evidence("c2"), [feedback()], store=self.store)
        llm.return_value = json.dumps({"candidates": [{"value_text": "教育では自律性を重視する", "evidence_ids": ["c1", "c2"]}]})
        candidates = generate_common_candidates("P0001", self.store, llm)
        self.assertEqual(candidates[0]["evidence_count"], 2)
        self.assertEqual(confirmed_common_values("P0001", self.store), [])
        self.assertIn("json_schema", llm.call_args.kwargs)
        confirm_common_value("P0001", candidates[0]["common_value_id"], RATINGS[1], "教育の場面では主体性を重視する", self.store)
        confirmed = confirmed_common_values("P0001", self.store)
        self.assertEqual(confirmed[0]["value_text"], "教育の場面では主体性を重視する")
        self.assertEqual(generate_common_candidates("P0001", self.store, llm), [])
        with self.assertRaises(ValueError):
            confirm_common_value("P0002", candidates[0]["common_value_id"], RATINGS[0], store=self.store)
        confirm_common_value("P0001", candidates[0]["common_value_id"], RATINGS[2], "条件次第です", self.store)
        self.assertEqual(confirmed_common_values("P0001", self.store), [])

    # 共通評価の部分保存後は旧確認状態を使わず再試行で復旧することを検証する関数
    def test_common_feedback_projection_failure(self):
        for cid in ("c1", "c2"):
            persist_learning(evidence(cid), [feedback()], store=self.store)
        row = generate_common_candidates("P0001", self.store, Mock(return_value=json.dumps({"candidates": [{"value_text": "教育で主体性を重視する", "evidence_ids": ["c1", "c2"]}]})))[0]
        cid = row["common_value_id"]
        confirm_common_value("P0001", cid, RATINGS[0], store=self.store)
        self.assertEqual(len(confirmed_common_values("P0001", self.store)), 1)
        sheet = self.spreadsheet.worksheet("common_values")
        sheet.fail_update = True
        with self.assertRaises(RuntimeError):
            confirm_common_value("P0001", cid, RATINGS[2], "条件次第", self.store)
        self.assertEqual(confirmed_common_values("P0001", self.store), [])
        sheet.fail_update = False
        confirm_common_value("P0001", cid, RATINGS[2], "条件次第", self.store)
        self.assertEqual(len(self.store.rows("common_value_feedback", "P0001")), 2)
        confirm_common_value("P0001", cid, RATINGS[0], store=self.store)
        self.assertEqual(len(confirmed_common_values("P0001", self.store)), 1)
        count = len(self.store.rows("common_value_feedback", "P0001"))
        confirm_common_value("P0001", cid, RATINGS[0], store=self.store)
        self.assertEqual(len(self.store.rows("common_value_feedback", "P0001")), count)

    # 不正な共通候補の根拠IDを拒否することを検証する関数
    def test_invalid_common_evidence(self):
        for cid in ("c1", "c2"):
            persist_learning(evidence(cid), [feedback()], store=self.store)
        for ids in (["c1", "c1"], ["c1", "other-user"], ["c1"]):
            with self.assertRaises(ValueError):
                generate_common_candidates("P0001", self.store, Mock(return_value=json.dumps({"candidates": [{"value_text": "仮説", "evidence_ids": ids}]})))
        self.assertEqual(self.store.rows("common_values", "P0001"), [])

    # 移行のdry-run・再実行・未変換レコードの報告を検証する関数
    def test_migration_dry_run_and_apply(self):
        corrections = [{"correction_id": "old1", "user_id": "P0001", "session_id": "s1", "news_id": "n1", "correction_text": "原文", "created_at": "2025-01-01"}]
        history = [dict(feedback(), user_id="P0001", correction_id="old1", feedback_id="f1", created_at="2025-01-01"), dict(feedback(), user_id="P0001", correction_id="missing", feedback_id="f2")]
        plan = plan_migration("P0001", corrections, history, [])
        report = run_migration(plan, "P0001", self.store)
        self.assertEqual(report["failed"], 1)
        self.assertEqual(self.saved, {})
        self.assertEqual(self.store.rows("correction_evidence", "P0001"), [])
        report = run_migration(plan, "P0001", self.store, apply=True, save_fn=self.save_memory)
        self.assertEqual(report["migrated"], 2)
        report = run_migration(plan, "P0001", self.store, apply=True, save_fn=self.save_memory)
        self.assertEqual(report["skipped"], 2)
        self.assertEqual(len(self.saved), 1)  # 旧未分類の価値観は原本に残し、検索へ再登録しない

    # RAGで否定・未確認・他人の価値観が混入しないことを検証する関数
    def test_rag_filters_unconfirmed_and_other_user(self):
        from value_rag import fetch_value_rag
        root = evidence()
        self.store.stage("correction_evidence", root)
        records = [dict(user_id="P0001", final_type="value", correction_revision_id=root["revision_id"], schema_version="2", value_text="確認済み", confirmation_status="confirmed", individual_value_id="iv1", correction_id="c1"),
                   dict(user_id="P0001", schema_version="2", value_text="否定仮説", confirmation_status="rejected"),
                   dict(user_id="P0002", schema_version="2", value_text="他人", confirmation_status="confirmed")]
        legacy = [dict(user_id="P0001", text="AIの仮説：否定された仮説\n本人の評価：違う\n【本人による訂正・補足】\n訂正\n\n【評価したニュース】\n記事")]
        # 検索条件を無視する不正なモック応答でもPython側で除外する。
        search = Mock(side_effect=lambda *a, **k: {"result": {"hits": [{"id": str(i), "fields": r} for i, r in enumerate(records if k.get("memory_type") == "individual_value" else legacy if k.get("memory_type") == "value_feedback" else [])]}})
        with patch("value_rag.schema_enabled", return_value=True), patch("value_rag.search_memories", search), patch("value_rag.confirmed_common_values", return_value=[]):
            result = fetch_value_rag("P0001", "学校", store=self.store)
        text = str(result)
        self.assertIn("確認済み", text)
        for unsafe in ("否定仮説", "否定された仮説", "他人"):
            self.assertNotIn(unsafe, text)
        individual_call = next(c for c in search.call_args_list if c.kwargs.get("memory_type") == "individual_value")
        self.assertIn("metadata_filter", individual_call.kwargs)

    # 対話保存の最新訂正・所有者と新形式連携を検証する関数
    def test_dialogue_save_latest_and_owner(self):
        import dialogue_data_interface as interface
        analysis = [{"msg_id": "msg_1", "original_text": "AI原文", "corrected_text": "最後の訂正",
                     "ai_difference_reason": "AI理由", "user_final_difference_reason": "", "feedback_items": [feedback()], "user_added": "追加"}]
        kwargs = dict(session_id="s1", user_a_id="P0001", user_b_id="P0002", topic_data={"type": "free", "text": "教育"},
            messages=[{"msg_id": "msg_1", "speaker_id": "P0001", "content": "AI原文"}],
            corrections=[{"msg_id": "msg_1", "correction_text": "古い訂正", "selected_type": "value", "final_type": "value"}, {"msg_id": "msg_1", "correction_text": "最後の訂正", "selected_type": "value", "final_type": "value"}], analysis_feedback=analysis)
        with patch.object(interface, "schema_enabled", return_value=True), patch.object(interface, "save_value_feedback"), patch("value_learning.ValueStore", return_value=self.store):
            self.assertTrue(interface.save_dialogue_session_result(**kwargs))
            self.assertTrue(interface.save_dialogue_session_result(**kwargs))
            self.assertEqual(len(self.store.rows("correction_evidence", "P0001")), 1)
            row = self.store.rows("correction_evidence", "P0001")[0]
            self.assertEqual(row["user_corrected_text"], "最後の訂正")
            self.assertEqual(row["msg_id"], "msg_1")
            kwargs["messages"][0]["speaker_id"] = "P0002"
            with self.assertRaises(ValueError):
                interface.save_dialogue_session_result(**kwargs)

    # 対話プロンプトの優先順位と通常生成をモックで検証する関数
    def test_dialogue_generation_priority(self):
        import dialogue_generator
        persona = {"profile": {}, "topic_memories": ["具体的意見"], "individual_values": ["個別の判断"], "common_values": ["共通の判断"]}
        with patch.object(dialogue_generator, "call_llm", return_value="本人を模倣した発言") as llm:
            result = dialogue_generator.generate_dialogue_turn("P0001", persona, {"type": "free", "text": "教育"}, [], [{"correction_text": "現在の訂正"}])
        self.assertEqual(result["content"], "本人を模倣した発言")
        prompt = llm.call_args.kwargs["prompt"]
        positions = [prompt.index(t) for t in ("現在の訂正", "具体的意見", "個別の判断", "共通の判断", "基本プロフィールおよび性格特性")]
        self.assertEqual(positions, sorted(positions))
        self.assertFalse(llm.call_args.kwargs["json_mode"])

    # 全評価をSheetsへ残し非使用レコードをPineconeに送らないことを検証する関数
    def test_all_ratings_persist_but_only_usable_are_indexed(self):
        items = [feedback(r, "本人の訂正", i) for i, r in enumerate(RATINGS, start=1)]
        persist_learning(evidence(), items, "直接の追加", self.store)
        rows = self.store.rows("individual_values", "P0001")
        self.assertEqual(len(rows), 5)
        self.assertEqual(len(self.saved), 4)  # 訂正1件と使用可能な個別価値観3件
        indexed_text = "\n".join(r["text"] for r in self.saved.values())
        self.assertNotIn("本人の評価：違う", indexed_text)
        self.assertEqual(len([r for r in rows if r["pinecone_sync_status"] == "not_applicable"]), 2)

    # Pinecone成功後の状態記録失敗も固定IDで復旧することを検証する関数
    def test_sync_status_failure_replays_same_id(self):
        self.store.stage("correction_evidence", evidence())
        self.spreadsheet.worksheet("correction_evidence").fail_update = True
        with self.assertRaises(RuntimeError):
            self.store.sync("P0001")
        self.assertEqual(len(self.saved), 1)
        self.spreadsheet.worksheet("correction_evidence").fail_update = False
        self.store.sync("P0001")
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.store.rows("correction_evidence", "P0001")[0]["pinecone_sync_status"], "synced")

    # 旧Sheetsと旧Pineconeが別の評価IDでも二重移行しないことを検証する関数
    def test_legacy_migration_deduplicates_and_preserves_dialogue(self):
        corrections = [{"correction_id": "old1", "user_id": "P0001", "correction_text": "本人原文"}]
        sheet_feedback = [dict(feedback(), user_id="P0001", correction_id="old1", feedback_id="legacy-uuid4")]
        records = [{"id": "value-feedback-old1-1", "fields": {"memory_type": "value_feedback", "correction_id": "old1", "user_id": "P0001", **feedback()}},
            {"id": "dialogue_s1_msg_1", "fields": {"memory_type": "dialogue_correction", "user_id": "P0001", "session_id": "s1", "msg_id": "msg_1", "original_text": "AI発言", "corrected_text": "本人の訂正", "topic": "議論"}}]
        plan = plan_migration("P0001", corrections, sheet_feedback, records)
        self.assertEqual(len(plan["individual_values"]), 1)
        self.assertEqual(plan["individual_values"][0]["feedback_id"], "legacy-uuid4")
        dialogue = next(r for r in plan["corrections"] if r["source_type"] == "dialogue")
        self.assertEqual(dialogue["user_corrected_text"], "本人の訂正")
        self.assertEqual(dialogue["created_at"], "")

    # 異なるユーザーの保存先と根拠を分離することを検証する関数
    def test_namespaces_and_evidence_owner(self):
        for uid in ("P0001", "P0002"):
            persist_learning(evidence(uid=uid), [feedback()], store=self.store)
        self.assertEqual(len(self.saved), 4)
        self.assertEqual(len(self.store.rows("individual_values", "P0001")), 1)
        self.assertEqual(len(self.store.rows("individual_values", "P0002")), 1)
        with self.assertRaises(ValueError):
            individual_from_feedback(dict(feedback(), user_id="P0002"), evidence())

    # 対話開始時の話題別個別価値観と共通価値観の分離を検証する関数
    def test_persona_start_uses_safe_rag(self):
        import dialogue_data_interface as interface
        memories = {"topic_memories": ["具体的原文"], "individual_values": ["個別"], "common_values": ["共通"], "general_values": ["共通"]}
        with patch.object(interface, "get_user", return_value={"big5": {}}), patch.object(interface, "fetch_value_rag", return_value=memories) as fetch:
            persona = interface.fetch_dialogue_persona("P0001", "今回の学校の話題")
        self.assertEqual(persona["individual_values"], ["個別"])
        self.assertEqual(persona["common_values"], ["共通"])
        self.assertEqual(fetch.call_args.args[:2], ("P0001", "今回の学校の話題"))

    # SDKへのNamespace・フィルタ・メタデータ指定を検証する関数
    def test_pinecone_adapter_and_read_only_enumeration(self):
        import pinecone_client
        index = Mock()
        index.search.return_value = {"result": {"hits": []}}
        index.list.return_value = iter([{"vectors": [{"id": "r1"}]}])
        index.fetch.return_value = {"vectors": {"r1": {"metadata": {"user_id": "P0001", "text": "原文"}}}}
        with patch.object(pinecone_client, "rag_backend", return_value="pinecone"), patch.object(pinecone_client, "get_pinecone_index", return_value=index):
            pinecone_client.search_memories("P0001", "話題", "individual_value", metadata_filter={"confirmation_status": {"$eq": "confirmed"}})
        self.assertEqual(index.search.call_args.kwargs["namespace"], "P0001")
        self.assertIn("$and", index.search.call_args.kwargs["query"]["filter"])
        rows = list(pinecone_client.iter_memory_records("P0001", index))
        self.assertEqual(rows[0]["fields"]["text"], "原文")
        index.upsert_records.assert_not_called()
        with self.assertRaises(ValueError):
            pinecone_client.validate_integrated_index_configuration({"embed": None})
        self.assertTrue(pinecone_client.validate_integrated_index_configuration({"embed": {"model": "multilingual-e5-large", "field_map": {"text": "text"}}}))

    # ニュースの予測が安全な価値観と具体的意見を利用することを検証する関数
    def test_news_prediction_uses_safe_rag(self):
        import opinion_generator
        # 予測の正常な戻り値まで検証して画面への互換性を確認する。
        with patch.object(opinion_generator, "fetch_value_rag", return_value={"topic_memories": ["具体的意見"], "individual_values": ["個別判断"], "common_values": ["確認済み共通"]}) as rag, patch.object(opinion_generator, "get_user", return_value=None), patch.object(opinion_generator, "call_llm", return_value=json.dumps({"predicted_opinion_id": 1, "inferred_tendencies": [], "prediction_reason": "根拠"})) as llm:
            result = opinion_generator.predict_user_opinion("P0001", {"title": "記事", "summary": "学校"}, {"gradient_opinions": ["意見"] * 7, "alternative_perspectives": [{"opinion": "別意見"}] * 3})
        self.assertEqual(result["retrieved_feedback_count"], 2)
        self.assertEqual(result["predicted_opinion_id"], "1")
        self.assertEqual(rag.call_args.args[0], "P0001")
        prompt = llm.call_args.args[0] if llm.call_args.args else llm.call_args.kwargs["prompt"]
        self.assertIn("個別判断", prompt)
        self.assertIn("確認済み共通", prompt)

    # 変更ファイルが構文解析可能で関数コメントがあることを検証する関数
    def test_changed_files_parse(self):
        root = Path(__file__).resolve().parents[1]
        names = ["correction_types.py", "pages/correction_ui.py", "database.py", "value_models.py", "value_store.py", "value_learning.py", "value_rag.py", "value_migration.py", "pinecone_client.py",
                 "app.py", "dialogue_data_interface.py", "dialogue_generator.py", "opinion_generator.py", "pages/avatar_page.py", "pages/dialogue_page.py", "pages/value_review.py"]
        for name in names:
            ast.parse((root / name).read_text(encoding="utf-8"), filename=name)
        for name in ("correction_types.py", "pages/correction_ui.py", "value_models.py", "value_store.py", "value_learning.py", "value_rag.py", "value_migration.py", "pages/value_review.py"):
            lines = (root / name).read_text(encoding="utf-8").splitlines()
            for i, line in enumerate(lines):
                if line.lstrip().startswith("def "):
                    self.assertTrue(lines[i-1].strip().startswith("# "), (name, i+1))


if __name__ == "__main__":
    unittest.main()
