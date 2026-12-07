"""PostgreSQLの価値観原本・版・Pinecone同期状態。旧表形式は明示モックのみ。"""
from performance_metrics import timed
import json
import threading
from contextlib import nullcontext
from functools import wraps
import inspect
from value_models import SCHEMA_VERSION, USABLE_STATUSES, now_iso, searchable_text
from correction_types import allows_value_feedback

SYNC_COLUMNS = ["schema_version", "pinecone_record_id", "pinecone_sync_status", "sync_error"]
HEADERS = {
    "correction_evidence": ["correction_id", "user_id", "source_type", "session_id", "news_id", "msg_id",
        "context_title", "context_text", "original_ai_text", "user_corrected_text", "user_reason", "created_at",
        "selected_opinion_id", "selected_opinion_text", "has_user_correction", "prediction_matched",
        "user_final_opinion", "ai_difference_reason", "user_final_difference_reason", "previous_message", "partner_id"] + SYNC_COLUMNS,
    "individual_values": ["individual_value_id", "user_id", "feedback_id", "correction_id", "source_type",
        "context_title", "context_text", "ai_hypothesis", "user_rating", "user_correction", "value_text", "condition_text",
        "evidence_ids", "confirmation_status", "created_at", "updated_at", "condition_status", "value_origin",
        "original_confirmation_status", "generalized_text", "generalization_status"] + SYNC_COLUMNS,
    "common_values": ["common_value_id", "user_id", "value_text", "contexts", "evidence_ids", "evidence_count",
        "confirmation_status", "created_at", "updated_at", "ai_value_text", "extraction_key", "latest_feedback_id", "schema_version"],
    "common_value_feedback": ["common_feedback_id", "common_value_id", "user_id", "ai_hypothesis", "user_rating",
        "user_correction", "value_text", "confirmation_status", "created_at", "schema_version"],
}
# 既存の列順を固定し、必要な項目だけ末尾に追加する。
LEGACY_HEADERS = {name: list(headers) for name, headers in HEADERS.items()}
HEADERS["correction_evidence"] += ["selected_type", "final_type", "updated_at", "input_kind", "revision_id"]
HEADERS["individual_values"] += ["correction_revision_id", "final_type"]
HEADERS["correction_revisions"] = ["revision_id", "correction_id", "user_id", "parent_revision_id", "revision_number",
    "selected_type", "final_type", "user_corrected_text", "input_kind", "user_final_opinion", "user_reason",
    "created_at", "updated_at", "confirmed_value"] + SYNC_COLUMNS
JSON_COLUMNS = {"contexts", "evidence_ids"}
STORE_LOCK = threading.RLock()


# 値をSheetsのセルに変換する関数
def cell_value(key, value):
    if key in JSON_COLUMNS and not isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return "" if value is None else value


# Sheetsが返す真偽値表記の差を正規化して原本を比較する関数
def comparable_cell(key, value):
    if key in ("has_user_correction", "prediction_matched", "confirmed_value"):
        return str(value).strip().lower()
    if key in ("selected_type", "final_type"):
        return str(value or "unknown")
    if key == "input_kind":
        return str(value or "replacement")
    return str(cell_value(key, value))


# シートの見出しが期待する順序か検証する関数
def check_headers(sheet, name):
    actual = sheet.row_values(1)
    expected = HEADERS[name]
    legacy = LEGACY_HEADERS.get(name, expected)
    if actual[:len(expected)] != expected and not (
        len(legacy) <= len(actual) < len(expected) and actual == expected[:len(actual)]
    ):
        raise ValueError(f"{name}の見出しが不一致です。既存列は変更せず、セットアップ手順を確認してください。")


# 1から始まる列番号をSheetsの列名へ変換する関数
def column_name(number):
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


# 明示操作に限り新規シートと末尾列だけを安全に準備する関数
def setup_value_sheets(spreadsheet, apply=False):
    if type(spreadsheet).__module__.startswith("gspread"):
        raise ValueError("Google Sheetsへの新規書き込みは停止されています。")
    from postgres_storage import PostgresDatabase
    if isinstance(spreadsheet, PostgresDatabase):
        # 移行済み表は作成・変更しない。既存列が読めることだけを確認する。
        for name in HEADERS:
            spreadsheet.records(name)
        return [{"table": name, "action": "keep"} for name in HEADERS]
    from gspread.exceptions import WorksheetNotFound
    plan = []
    for name, headers in HEADERS.items():
        try:
            sheet = spreadsheet.worksheet(name)
        except WorksheetNotFound:
            plan.append({"sheet": name, "action": "create", "headers": headers})
            if apply:
                sheet = spreadsheet.add_worksheet(title=name, rows=1000, cols=len(headers))
                sheet.update(range_name="A1", values=[headers], value_input_option="RAW")
            continue
        if not sheet.row_values(1):
            if sheet.get_all_values():
                raise ValueError(f"{name}は見出しが空でデータがあります。自動変更しません。")
            plan.append({"sheet": name, "action": "initialize_headers", "headers": headers})
            if apply:
                sheet.update(range_name="A1", values=[headers], value_input_option="RAW")
        else:
            check_headers(sheet, name)
            actual = sheet.row_values(1)
            if len(actual) < len(headers):
                plan.append({"sheet": name, "action": "append_headers", "headers": headers[len(actual):]})
                if apply:
                    if getattr(sheet, "col_count", len(headers)) < len(headers):
                        sheet.resize(cols=len(headers))
                    start = column_name(len(actual) + 1) + "1"
                    sheet.update(range_name=start, values=[headers[len(actual):]], value_input_option="RAW")
            else:
                plan.append({"sheet": name, "action": "keep"})
    return plan


class ValueStore:
    # 既存接続またはモック接続を受け取る関数
    def __init__(self, spreadsheet=None):
        if spreadsheet is None:
            from database import get_spreadsheet
            spreadsheet = get_spreadsheet()
        if type(spreadsheet).__module__.startswith("gspread"):
            raise ValueError("アプリの保存先はPostgreSQLに限定されています。")
        self.spreadsheet = spreadsheet

    # 原本・履歴・現在版を単一のDBトランザクションにする関数
    def transaction(self):
        from postgres_storage import PostgresDatabase
        return self.spreadsheet.transaction() if isinstance(self.spreadsheet, PostgresDatabase) else nullcontext()

    # 新規シートを取得して列順を検証する関数
    def sheet(self, name):
        sheet = self.spreadsheet.worksheet(name)
        check_headers(sheet, name)
        return sheet

    # 本人のレコードだけを読み出す関数
    def rows(self, name, user_id):
        from access_control import require_owner
        require_owner(user_id)
        if not user_id:
            raise ValueError("ユーザーIDが必要です。")
        from postgres_storage import PostgresDatabase
        if isinstance(self.spreadsheet, PostgresDatabase):
            result = self.spreadsheet.records(name, user_id)
            for record in result:
                for key in JSON_COLUMNS & record.keys():
                    record[key] = json.loads(record[key] or "[]")
            return result
        from gspread.exceptions import WorksheetNotFound
        try:
            records = self.sheet(name).get_all_records()
        except WorksheetNotFound:
            return []
        result = []
        for record in records:
            if str(record.get("user_id", "")) != user_id:
                continue
            for key in JSON_COLUMNS & record.keys():
                if isinstance(record[key], str):
                    record[key] = json.loads(record[key] or "[]")
            result.append(record)
        return result

    # 原本を固定IDで保存して異なる内容の再利用を拒否する関数
    @timed('values.db_save')
    # 処理内容を変更せず所要時間を計測する関数
    def put(self, name, record, mutable=False):
        from access_control import require_owner
        require_owner(record.get("user_id"), write=True)
        headers = HEADERS[name]
        key = headers[0]
        if not record.get(key) or not record.get("user_id"):
            raise ValueError("レコードIDとユーザーIDが必要です。")
        from postgres_storage import PostgresDatabase
        if isinstance(self.spreadsheet, PostgresDatabase):
            return self.spreadsheet.put_value(name, record, mutable)
        with STORE_LOCK:
            sheet = self.sheet(name)
            if sheet.row_values(1)[:len(headers)] != headers:
                raise ValueError(f"{name}の末尾列を明示セットアップで追加してから保存してください。")
            rows = sheet.get_all_records()
            for index, old in enumerate(rows, start=2):
                if str(old.get(key)) != str(record[key]):
                    continue
                if old.get("user_id") != record["user_id"]:
                    # 旧データで同じ訂正IDが別ユーザーに存在しても、本人の行だけを扱う。
                    continue
                if not mutable:
                    ignored = {"created_at", "updated_at", "pinecone_sync_status", "sync_error", "pinecone_record_id"}
                    for field in headers:
                        if field in ("revision_id", "correction_revision_id") and not old.get(field):
                            from correction_types import initial_revision_id
                            old[field] = initial_revision_id(record["user_id"], record["correction_id"])
                        if field not in ignored and comparable_cell(field, record.get(field, "")) != comparable_cell(field, old.get(field, "")):
                            raise ValueError(f"原本と再試行内容が異なります: {record[key]} / {field}")
                    return old
                record = dict(record, created_at=old.get("created_at") or record.get("created_at", ""))
                sheet.update(range_name=f"A{index}", values=[[cell_value(h, record.get(h, "")) for h in headers]], value_input_option="RAW")
                return record
            sheet.append_row([cell_value(h, record.get(h, "")) for h in headers], value_input_option="RAW")
            return record

    # 原本を先に保存して同期待ち状態を永続化する関数
    @timed('values.stage')
    # 処理内容を変更せず所要時間を計測する関数
    def stage(self, name, record):
        record = dict(record)
        record["schema_version"] = SCHEMA_VERSION
        record["pinecone_record_id"] = f"{name}-v2-{record['user_id']}-{record[HEADERS[name][0]]}"
        usable = name in ("correction_evidence", "correction_revisions") or (record.get("confirmation_status") in USABLE_STATUSES and allows_value_feedback(record))
        record["pinecone_sync_status"] = "pending" if usable else "not_applicable"
        record["sync_error"] = ""
        return self.put(name, record)

    # 本人の同期待ち原本を再送して成功と失敗を記録する関数
    @timed('rag.sync', failed_key="failed")
    # 処理内容を変更せず所要時間を計測する関数
    def sync(self, user_id, save_fn=None):
        from evaluation_context import assert_learning_allowed
        assert_learning_allowed()
        if save_fn is None:
            from pinecone_client import save_memory
            save_fn = save_memory
        report = {"synced": 0, "skipped": 0, "failed": 0, "errors": []}
        from correction_types import effective_corrections, is_current_record, correction_type
        current = effective_corrections(self, user_id)
        from news_feedback import feedback_by_correction, with_feedback
        feedbacks = feedback_by_correction(self,user_id)
        for name in ("correction_evidence", "correction_revisions", "individual_values"):
            for row in self.rows(name, user_id):
                if row.get("pinecone_sync_status") not in ("pending", "failed"):
                    report["skipped"] += 1
                    continue
                root = current.get(row.get("correction_id"))
                if (root is None or (name == "individual_values" and (not is_current_record(row, current) or not allows_value_feedback(root)))
                        or (name != "individual_values" and row.get("revision_id") != root["revision_id"])):
                    report["skipped"] += 1
                    continue
                try:
                    projection = row if name == "individual_values" else with_feedback(root,feedbacks)
                    metadata = {k: v for k, v in projection.items() if k not in ("pinecone_sync_status", "sync_error", "pinecone_record_id", "participant_feedback")}
                    if projection.get("participant_feedback"):
                        metadata["participant_feedback_category"] = projection["participant_feedback"]["category"] or ""
                        metadata["participant_feedback_text"] = projection["participant_feedback"]["text"]
                    # Pineconeはネスト構造を受け付けないため、根拠IDは文字列配列で渡す。
                    memory_type = ("dialogue_correction" if row.get("source_type") == "dialogue" else "correction") if name != "individual_values" else "individual_value"
                    if name != "individual_values":
                        memory_type = {"style": "style_correction", "unknown": "unclassified_correction"}.get(correction_type(root), memory_type)
                    save_fn(memory_id=row["pinecone_record_id"], user_id=user_id, memory_type=memory_type,
                            text=searchable_text(projection, "individual_values" if name == "individual_values" else "correction_evidence"), metadata={k: v for k, v in metadata.items() if k != "user_id"})
                    row["pinecone_sync_status"], row["sync_error"] = "synced", ""
                    self.put(name, row, mutable=True)
                    report["synced"] += 1
                except Exception as exc:
                    row["pinecone_sync_status"], row["sync_error"] = "failed", type(exc).__name__
                    self.put(name, row, mutable=True)
                    report["failed"] += 1
                    report["errors"].append({"id": row[HEADERS[name][0]], "reason": type(exc).__name__})
        return report


# 確認操作の読取・履歴追加・現在状態更新を原子的に実行する関数
def atomic_value_operation(function):
    signature = inspect.signature(function)

    @wraps(function)
    # 呼出時のストアを維持して確認処理を実行する関数
    def wrapped(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        store = bound.arguments.get("store") or ValueStore()
        bound.arguments["store"] = store
        with store.transaction():
            return function(*bound.args, **bound.kwargs)
    return wrapped
