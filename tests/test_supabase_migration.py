"""外部接続なしのバックアップ・検査・SQL生成回帰テスト。"""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from migration_tools.build_schema import build_schema
from migration_tools.prepare import (build_versions, generate_sql, initial_revision_id, inspect_sheets,
                                     load_backup, prepare, projected_text, sql_value, technical_id)
from migration_tools.schema import COLUMNS, TABLES
from migration_tools.sheets_backup import (cell_value, content_digest, digest, export_backup,
                                         extract_sheets, json_bytes, protected_directory)


# セルのAPI表現を生成する関数
def cell(value):
    if value is None:
        return {}
    kind = "boolValue" if isinstance(value, bool) else "numberValue" if isinstance(value, (int, float)) else "stringValue"
    return {"userEnteredValue": {kind: value}, "effectiveValue": {kind: value}, "formattedValue": str(value)}


# 11シートを含むAPIレスポンスを作る関数
def snapshot(rows=None):
    rows = rows or {}
    return {"spreadsheetId": "mock-only", "sheets": [
        {"properties": {"title": name, "sheetId": index, "gridProperties": {"rowCount": 100, "columnCount": len(cols)}},
         "data": [{"rowData": [{"values": [cell(c) for c in cols]}] + [
             {"values": [cell(r.get(c)) for c in cols]} for r in rows.get(name, [])]}]}
        for index, (name, cols) in enumerate(COLUMNS.items())]}


# スナップショットを純粋検査へ渡す関数
def inspect(rows):
    return inspect_sheets({"snapshot_id": "f13c338d-14af-4bfe-8584-4768aa91f16f"}, extract_sheets(snapshot(rows)))


# 初期訂正と本人を含むfixtureを作る関数
def base_rows():
    return {"users": [{"user_id": "P0001"}, {"user_id": "P0002"}],
            "correction_evidence": [{"user_id": "P0001", "correction_id": "c1", "source_type": "dialogue",
                                     "final_type": "unknown", "selected_type": "unknown",
                                     "original_ai_text": "元文\n  ", "user_corrected_text": "訂正文"}]}


class BackupTests(unittest.TestCase):
    # 偽接続でGit除外検証を差し替えたバックアップを作る関数
    def export(self, directory, first=None, second=None):
        first = first or snapshot()
        client = Mock()
        client.fetch_sheet_metadata.side_effect = [first, second or first]
        with patch("migration_tools.sheets_backup.protected_directory", side_effect=lambda p: Path(p)):
            manifest = export_backup(client, directory)
        return manifest, client

    # 11シートを一括GETだけで2回保存する関数
    def test_all_sheets_readonly_and_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "backup"
            manifest, client = self.export(directory)
            self.assertEqual(client.fetch_sheet_metadata.call_count, 2)
            client.fetch_sheet_metadata.assert_called_with(params={"includeGridData": "true"})
            self.assertTrue(manifest["stable_two_reads"])
            self.assertEqual(len(load_backup(directory)[1]), 11)
            self.assertEqual([c[0] for c in client.method_calls], ["fetch_sheet_metadata"] * 2)

    # 既存ディレクトリを上書きしない関数
    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileExistsError):
                self.export(Path(tmp))

    # 変更を検出したsnapshotを移行に使わせない関数
    def test_changing_source_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "backup"
            self.export(directory, snapshot(), snapshot({"users": [{"user_id": "P1"}]}))
            with self.assertRaises(ValueError):
                load_backup(directory)

    # 原本ファイルの改変を検出する関数
    def test_tampered_file_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "backup"
            self.export(directory)
            with (directory / "snapshot.json").open("ab") as stream:
                stream.write(b" ")
            with self.assertRaises(ValueError):
                load_backup(directory)

    # 行展開を改変しhashだけ更新しても拒否する関数
    def test_rows_must_match_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "backup"
            self.export(directory)
            (directory / "rows.json").write_bytes(json_bytes([]))
            manifest = json.loads((directory / "manifest.json").read_text())
            manifest["files"]["rows.json"] = digest((directory / "rows.json").read_bytes())
            (directory / "manifest.json").write_bytes(json_bytes(manifest))
            with self.assertRaises(ValueError):
                load_backup(directory)

    # 途中空行と座標と非ASCII文字を保持する関数
    def test_row_order_empty_rows_unicode_offsets(self):
        data = snapshot()
        data["sheets"][0]["data"].append({"startRow": 3, "startColumn": 1,
                                        "rowData": [{"values": [cell("  日本語\n\u3000０１  ")]}]})
        result = extract_sheets(data)[0]
        self.assertEqual([r["row_number"] for r in result["rows"]], [1, 2, 3, 4])
        self.assertEqual(result["rows"][1]["cells"], [])
        self.assertEqual(cell_value(result["rows"][3]["cells"][1]), "  日本語\n\u3000０１  ")

    # 数式と評価値と表示値を別々に保持する関数
    def test_formula_and_numeric_and_boolean_preserved(self):
        formula = {"userEnteredValue": {"formulaValue": "=1+1"}, "effectiveValue": {"numberValue": 2},
                   "formattedValue": "02"}
        self.assertEqual(cell_value(formula), "=1+1")
        self.assertEqual(projected_text(formula), "2")
        self.assertFalse(cell_value(cell(False)))
        self.assertEqual(cell_value(cell(0)), 0)
        self.assertEqual(projected_text(cell("0001")), "0001")

    # エラー数式を通常の文章として扱わない関数
    def test_formula_error_rejected(self):
        with self.assertRaises(ValueError):
            projected_text({"effectiveValue": {"errorValue": {"type": "ERROR"}}})

    # Git領域外への保存を拒否する関数
    def test_backup_path_outside_exclusion_rejected(self):
        with self.assertRaises(ValueError):
            protected_directory(Path(__file__).resolve().parent / "pii")

    # snapshot全体の変更をハッシュに反映する関数
    def test_hash_changes_on_original_whitespace(self):
        a = snapshot({"users": [{"user_id": "P1"}]})
        b = snapshot({"users": [{"user_id": "P1 "}]})
        self.assertNotEqual(content_digest(a), content_digest(b))


class InspectionTests(unittest.TestCase):
    # 実機ヘッダー別名を原本を変えずに対応付ける関数
    def test_actual_header_alias_preserves_cells(self):
        data = snapshot({"users": [{"user_id": "P1"}], "corrections": [
            {"user_id": "P1", "correction_id": "c", "correction_text": "  原文\n ",
             "opinion_candidates_json": '{"main_issue":"論点"}'}]})
        sheet = next(s for s in data["sheets"] if s["properties"]["title"] == "corrections")
        sheet["data"][0]["rowData"][0]["values"][10] = cell("user_input_text")
        before = copy.deepcopy(data)
        report, raw, valid, _ = inspect_sheets({"snapshot_id": "test"}, extract_sheets(data))
        self.assertEqual(data, before)
        self.assertEqual(valid["corrections"][0]["data"]["correction_text"], "  原文\n ")
        self.assertIn("user_input_text", next(r for r in raw if r["sheet"] == "corrections")["headers"])
        self.assertEqual(report["error_count"], 0)

    # 重複キーは両方原本に残し両方を保留する関数
    def test_duplicate_keys_quarantine_all(self):
        report, raw, valid, _ = inspect({"users": [{"user_id": "P1"}, {"user_id": "P1"}]})
        self.assertEqual(len(valid["users"]), 0)
        self.assertEqual(report["issue_counts"]["duplicate_key"], 2)
        self.assertEqual(sum(r["sheet"] == "users" for r in raw), 3)

    # 同じニュースの提示を重複キーと誤判定しない関数
    def test_repeated_presentations_are_events(self):
        event = {"user_id": "P1", "news_id": "n", "session_id": "s"}
        report, _, valid, _ = inspect({"users": [{"user_id": "P1"}], "news_history": [event, event]})
        self.assertEqual(len(valid["news_history"]), 2)
        self.assertEqual(report["error_count"], 0)

    # 同じセッションの選択イベントを消さない関数
    def test_repeated_selections_preserved(self):
        report, _, valid, _ = inspect({"users": [{"user_id": "P1"}], "sessions": [
            {"user_id": "P1", "session_id": "s", "selected_news_id": "n1"},
            {"user_id": "P1", "session_id": "s", "selected_news_id": "n2"}]})
        self.assertEqual(len(valid["sessions"]), 2)
        self.assertEqual(report["error_count"], 0)

    # 存在しない本人を自動作成しない関数
    def test_missing_participant(self):
        report, _, valid, _ = inspect({"news_history": [{"user_id": "missing", "news_id": "n", "session_id": "s"}]})
        self.assertEqual(valid["news_history"], [])
        self.assertIn("missing_participant", report["issue_counts"])

    # 他人の訂正に評価を繋げない関数
    def test_cross_user_correction_fk_rejected(self):
        rows = base_rows()
        rows["value_feedback"] = [{"user_id": "P0002", "feedback_id": "f", "correction_id": "c1", "hypothesis_index": "1"}]
        report, _, valid, _ = inspect(rows)
        self.assertFalse(valid["value_feedback"])
        self.assertIn("missing_owned_correction", report["issue_counts"])

    # 本人確認のない旧分類を変更しない関数
    def test_unknown_is_never_promoted(self):
        rows = base_rows()
        report, _, valid, projections = inspect(rows)
        self.assertEqual(valid["correction_evidence"][0]["data"]["final_type"], "unknown")
        self.assertEqual(projections["heads"][0]["effective_fields"]["final_type"], "unknown")
        self.assertEqual(report["error_count"], 0)

    # ニュース専用分類と当初unknownをそのまま保持する関数
    def test_news_opinion_kept(self):
        rows = base_rows()
        rows["correction_evidence"][0].update(source_type="news", final_type="news_opinion")
        report, _, valid, _ = inspect(rows)
        self.assertEqual(valid["correction_evidence"][0]["data"]["selected_type"], "unknown")
        self.assertEqual(report["error_count"], 0)

    # 不正なJSONも原本層から失わない関数
    def test_invalid_json_preserved(self):
        rows = base_rows()
        rows["individual_values"] = [{"user_id": "P0001", "individual_value_id": "iv", "correction_id": "c1", "evidence_ids": "[broken"}]
        report, raw, valid, _ = inspect(rows)
        self.assertFalse(valid["individual_values"])
        self.assertIn("invalid_json_structure", report["issue_counts"])
        self.assertTrue(any("[broken" in json.dumps(r, ensure_ascii=False) for r in raw))

    # 個別価値観の確認状態・条件を勝手に変換しない関数
    def test_confirmation_and_conditions_preserved(self):
        rows = base_rows()
        rows["individual_values"] = [{"user_id": "P0001", "individual_value_id": "iv", "correction_id": "c1",
                                      "evidence_ids": '["c1"]', "feedback_id": "revision-feedback-test",
                                      "confirmation_status": "uncertain", "condition_status": "unspecified",
                                      "generalization_status": "not_generated", "final_type": "unknown"}]
        report, _, valid, _ = inspect(rows)
        self.assertEqual(valid["individual_values"][0]["data"]["confirmation_status"], "uncertain")
        self.assertEqual(report["error_count"], 0)
        self.assertNotIn("unresolved_feedback_reference", report["issue_counts"])

    # 同じ評価slotの異なるIDを勝手に統合しない関数
    def test_duplicate_feedback_slot(self):
        rows = base_rows()
        rows["value_feedback"] = [{"user_id": "P0001", "feedback_id": f, "correction_id": "c1", "hypothesis_index": "1"}
                                  for f in ("f1", "f2")]
        report, _, valid, _ = inspect(rows)
        self.assertFalse(valid["value_feedback"])
        self.assertEqual(report["issue_counts"]["duplicate_feedback_slot"], 2)

    # PostgreSQLで格納できないNULを原本のJSONエスケープに保持する関数
    def test_nul_preserved_in_raw_only(self):
        rows = base_rows()
        rows["correction_evidence"][0]["user_corrected_text"] = "a\x00b"
        report, raw, valid, _ = inspect(rows)
        self.assertFalse(valid["correction_evidence"])
        self.assertIn("postgres_text_nul", report["issue_counts"])
        self.assertTrue(any("\\u0000" in json.dumps(r) for r in raw))

    # 現行と同じ初期版IDを導出する関数
    def test_initial_revision_compatible(self):
        from correction_types import initial_revision_id as current
        self.assertEqual(initial_revision_id("P0001", "c1"), current("P0001", "c1"))

    # 親チェーンの有効版を使い当初分類を保持する関数
    def test_revision_head_and_original_type(self):
        rows = base_rows()
        rows["correction_evidence"][0].update(final_type="value", selected_type="value")
        rows["correction_revisions"] = [{"user_id": "P0001", "correction_id": "c1", "revision_id": "r1",
            "parent_revision_id": initial_revision_id("P0001", "c1"), "revision_number": "1", "selected_type": "value",
            "final_type": "style", "input_kind": "instruction", "user_corrected_text": "柔らかく"}]
        report, _, _, projections = inspect(rows)
        head = projections["heads"][0]
        self.assertEqual(head["runtime_revision_id"], "r1")
        self.assertEqual(head["effective_fields"]["selected_type"], "value")
        self.assertEqual(head["effective_fields"]["final_type"], "style")
        self.assertEqual(report["error_count"], 0)

    # 分岐時に古い版を現在版へ復活させない関数
    def test_broken_revision_disables_head(self):
        rows = base_rows()
        rows["correction_revisions"] = [{"user_id": "P0001", "correction_id": "c1", "revision_id": "r1",
            "parent_revision_id": "missing", "revision_number": "1", "final_type": "content"}]
        report, _, _, projections = inspect(rows)
        self.assertFalse(projections["heads"])
        self.assertIn("invalid_revision_chain", report["issue_counts"])

    # 分類不正で隔離した改訂がある時も旧版を復活させない関数
    def test_quarantined_revision_disables_head(self):
        rows = base_rows()
        rows["correction_revisions"] = [{"user_id": "P0001", "correction_id": "c1", "revision_id": "r1",
            "parent_revision_id": initial_revision_id("P0001", "c1"), "revision_number": "1", "final_type": "AI-guessed"}]
        report, _, _, projections = inspect(rows)
        self.assertFalse(projections["heads"])
        self.assertIn("invalid_final_type", report["issue_counts"])

    # 異なる訂正が同じ版IDを持つ場合は現在版を生成しない関数
    def test_duplicate_initial_runtime_revision_rejected(self):
        rows = base_rows()
        rows["correction_evidence"][0]["revision_id"] = "same"
        second = dict(rows["correction_evidence"][0], correction_id="c2")
        rows["correction_evidence"].append(second)
        report, _, _, projections = inspect(rows)
        self.assertFalse(projections["heads"])
        self.assertIn("duplicate_runtime_revision", report["issue_counts"])

    # 未知の列構造でも全行が原本層に残り検査件数に含まれる関数
    def test_unknown_headers_quarantine_without_losing_rows(self):
        data = snapshot({"users": [{"user_id": "P1"}]})
        data["sheets"][0]["data"][0]["rowData"][0]["values"][0] = cell("unexpected")
        report, raw, valid, _ = inspect_sheets({"snapshot_id": "x"}, extract_sheets(data))
        self.assertEqual(report["counts"]["users"]["records"], 1)
        self.assertEqual(report["counts"]["users"]["quarantined_rows"], 1)
        self.assertFalse(valid["users"])
        self.assertEqual(sum(r["sheet"] == "users" for r in raw), 2)


class SQLTests(unittest.TestCase):
    # 文字列・引用符・改行を安全なSQLリテラルにする関数
    def test_sql_literal_escape(self):
        self.assertEqual(sql_value("a'\nb\\c"), "'a''\nb\\c'")
        self.assertEqual(sql_value(None), "NULL")
        with self.assertRaises(ValueError):
            sql_value("x\x00")
        from migration_tools.postgres import transaction_body
        self.assertEqual(transaction_body("-- header\r\nBEGIN;\r\nSELECT 'a\r\nb';\nCOMMIT;\r\n"), "SELECT 'a\r\nb';\n")

    # すべての定義列とRLSを含み破壊SQLがないことを確認する関数
    def test_schema_contains_all_columns_and_rls(self):
        ddl = build_schema()
        for name, columns in COLUMNS.items():
            self.assertIn("CREATE TABLE app." + TABLES[name], ddl)
            self.assertIn("ALTER TABLE app." + TABLES[name] + " ENABLE ROW LEVEL SECURITY", ddl)
            for col in columns:
                self.assertIn('"' + col + '" text', ddl)
        self.assertNotIn("ON DELETE CASCADE", ddl)
        self.assertNotIn("DROP TABLE", ddl)
        self.assertNotIn("GRANT INSERT", ddl)

    # 保存済みDDLと生成器の仕様が一致することを確認する関数
    def test_checked_in_schema_matches_generator(self):
        schema_path = Path(__file__).resolve().parents[1] / "migration_tools" / "001_supabase_schema.sql"
        self.assertEqual(schema_path.read_text(encoding="utf-8"), build_schema())

    # 技術IDは再実行で変わらず原IDと混同しない関数
    def test_technical_id_stable(self):
        self.assertEqual(technical_id("s", 1), technical_id("s", 1))
        self.assertNotEqual(technical_id("s", 1), technical_id("s", 2))

    # 原本ファイルと全11シートを原子投入するSQLを生成する関数
    def test_prepare_generates_transaction_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory, output = Path(tmp) / "source", Path(tmp) / "prepared"
            client = Mock()
            client.fetch_sheet_metadata.return_value = snapshot(base_rows())
            with patch("migration_tools.sheets_backup.protected_directory", side_effect=lambda p: Path(p)):
                export_backup(client, directory)
            with patch("migration_tools.prepare.protected_directory", side_effect=lambda p: Path(p)), \
                    patch("socket.socket.connect", side_effect=AssertionError("no network")):
                report, artifacts = prepare(directory, output)
            self.assertTrue(artifacts["apply_ready"])
            sql = (output / "load.sql").read_text(encoding="utf-8")
            self.assertIn("BEGIN;", sql)
            self.assertTrue(sql.endswith("COMMIT;\n"))
            self.assertIn("standard_conforming_strings = on", sql)
            self.assertIn("INSERT INTO private.migration_source_files", sql)
            self.assertIn("INSERT INTO app.correction_heads", sql)
            self.assertNotIn("ON CONFLICT", sql)
            self.assertNotIn("DELETE FROM", sql)
            self.assertNotIn("UPDATE app.", sql)

    # 不整合時は実行用load.sqlを作らない関数
    def test_errors_generate_review_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory, output = Path(tmp) / "source", Path(tmp) / "prepared"
            client = Mock()
            client.fetch_sheet_metadata.return_value = snapshot({"users": [{"user_id": "x"}, {"user_id": "x"}]})
            with patch("migration_tools.sheets_backup.protected_directory", side_effect=lambda p: Path(p)):
                export_backup(client, directory)
            with patch("migration_tools.prepare.protected_directory", side_effect=lambda p: Path(p)):
                report, artifacts = prepare(directory, output)
            self.assertFalse(artifacts["apply_ready"])
            self.assertTrue((output / "load.REVIEW_REQUIRED.sql").exists())
            self.assertFalse((output / "load.sql").exists())


if __name__ == "__main__":
    unittest.main()
