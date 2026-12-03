"""既存11表に対するアプリ用PostgreSQL境界。Google接続・DDL・データ削除は行わない。"""
from performance_metrics import Span, timed
import hashlib
import json
import re
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import wraps

from migration_tools.schema import COLUMNS, TABLES, KEYS

_connection = ContextVar("application_postgres_connection", default=None)
_registration = ContextVar("application_registration_request", default=None)
WRITE_LOCK = 724190821
JSON_COLUMNS = {"evidence_ids", "contexts"}
NUMERIC_COLUMNS = {"age", "extraversion", "agreeableness", "conscientiousness", "emotionality",
                   "creativity", "hypothesis_index", "revision_number", "evidence_count"}


# 元文字列を維持してPostgreSQLのtext列へ変換する関数
def text_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


# 既存画面が期待する数値・空欄の型を返す関数
def application_record(record):
    result = {k: "" if v is None else v for k, v in record.items()}
    for key in NUMERIC_COLUMNS & result.keys():
        if re.fullmatch(r"-?\d+", str(result[key])):
            result[key] = int(result[key])
    return result


# サーバー側設定だけから接続を作り認証情報を例外に出さない関数
@timed('db.connect')
# 処理内容を変更せず所要時間を計測する関数
def connect_application():
    from migration_tools.postgres import connection_settings, connect
    try:
        settings = connection_settings()
        settings["application_name"] = "news_revision_streamlit"
        return connect(settings)
    except Exception:
        raise RuntimeError("PostgreSQLへの接続に失敗しました。") from None


# 同じ操作内の関数呼出を単一トランザクションにまとめる関数
def database_write(function):
    @wraps(function)
    # 本番PostgreSQLだけを書込トランザクションで囲む関数
    def wrapped(*args, **kwargs):
        from evaluation_context import assert_learning_allowed
        assert_learning_allowed()
        import database
        backend = database.get_spreadsheet()
        if not isinstance(backend, PostgresDatabase):
            return function(*args, **kwargs)  # 明示注入された既存モックだけの互換経路。
        with backend.transaction():
            return function(*args, **kwargs)
    return wrapped


class PostgresDatabase:
    # 本番またはローカル統合テストの接続ファクトリを受け取る関数
    def __init__(self, connect_fn=None):
        self.connect_fn = connect_fn or connect_application
        self._pooled = connect_fn is None

    # 同じ操作では接続を再利用し最外の利用後にプールへ返す関数
    @contextmanager
    # 対象のデータ操作を実行する関数
    def connection(self):
        existing = _connection.get()
        if existing is not None:
            with Span('db.context_reuse') as span:
                span.record_db_acquisition('context')
            yield existing
            return
        import psycopg
        try:
            if self._pooled:
                from postgres_pool import application_connection
                lease = application_connection()
            else:
                lease = self.connect_fn()  # 移行・バッチ・テストが明示注入した接続は従来通り。
            with lease as conn:
                token = _connection.set(conn)
                try:
                    yield conn
                finally:
                    _connection.reset(token)
        except psycopg.Error:
            raise RuntimeError("PostgreSQLの処理に失敗しました。保存内容を変更せず再試行してください。") from None

    # プロセス間も含めて書込を直列化し全関連を原子的に保存する関数
    @contextmanager
    # 対象のデータ操作を実行する関数
    def transaction(self):
        from evaluation_context import assert_learning_allowed
        assert_learning_allowed()
        with self.connection() as conn:
            with conn.transaction():
                with Span('db.write_lock_wait'):
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (WRITE_LOCK,))
                from correction_jobs import worker_fence
                fence = worker_fence.get()
                if fence is not None:
                    fence(conn)
                yield conn

    # 登録ボタンの同じ要求に同じ参加者IDを返すための識別子を保持する関数
    @contextmanager
    # 対象のデータ操作を実行する関数
    def registration(self, request_id):
        token = _registration.set(request_id)
        try:
            yield
        finally:
            _registration.reset(token)

    # 同じ登録要求が既に保存済みか固定の原本UUIDで確認する関数
    def registered_user(self, request_id):
        raw_id = uuid.uuid5(uuid.NAMESPACE_URL, "news-revision:registration-row:" + request_id)
        with self.connection() as conn:
            row = conn.execute("SELECT user_id FROM app.participants WHERE raw_row_id=%s", (raw_id,)).fetchone()
            return row[0] if row else None

    # 既存呼出名を維持してPostgreSQLの表インターフェースを返す関数
    def worksheet(self, name):
        if name not in COLUMNS:
            raise ValueError("未対応のデータ表です。")
        return PostgresTable(self, name)

    def get_speech_style(self, user_id):
        from access_control import require_owner
        require_owner(user_id)
        from speech_style import initial_profile
        from psycopg.errors import UndefinedTable
        with self.connection() as conn:
            try:
                with conn.transaction():
                    row = conn.execute("SELECT profile FROM app.speech_style_profiles WHERE user_id=%s",
                                       (user_id.strip().upper(),)).fetchone()
            except UndefinedTable:
                # Read compatibility during rollout; writes still fail atomically
                # until the migration is installed, never silently losing choice.
                return initial_profile()
            return row[0] if row else initial_profile()

    def get_basic_profile(self, user_id):
        from access_control import require_owner
        from basic_profile import FIELDS
        from psycopg.errors import UndefinedColumn
        require_owner(user_id)
        with self.connection() as conn:
            try:
                with conn.transaction():
                    row = conn.execute("SELECT display_name,affiliation,position FROM app.participants WHERE user_id=%s",
                                       (user_id.strip().upper(),)).fetchone()
            except UndefinedColumn:
                return dict.fromkeys(FIELDS, "")  # Read compatibility before additive migration.
        return dict(zip(FIELDS, row)) if row else dict.fromkeys(FIELDS, "")

    def save_basic_profile(self, user_id, profile):
        from access_control import require_owner
        from basic_profile import profile_fields
        require_owner(user_id, write=True)
        current = self.get_basic_profile(user_id)
        fields = profile_fields(dict(current, **profile))
        with self.transaction() as conn:
            row = conn.execute("""UPDATE app.participants SET display_name=%s,affiliation=%s,position=%s
                WHERE user_id=%s RETURNING user_id""", (*fields.values(), user_id.strip().upper())).fetchone()
            if row is None:
                raise ValueError("プロフィールの保存先が見つかりません。")

    def save_speech_style(self, user_id, style_id):
        from access_control import require_owner
        require_owner(user_id, write=True)
        from speech_style import PRESETS, initial_profile
        if style_id not in PRESETS:
            raise ValueError("話し方の設定が不正です。")
        with self.transaction() as conn:
            conn.execute("""INSERT INTO app.speech_style_profiles(user_id,profile) VALUES(%s,%s::jsonb)
                ON CONFLICT(user_id) DO UPDATE SET
                profile=app.speech_style_profiles.profile || EXCLUDED.profile, updated_at=now()""",
                (user_id.strip().upper(), json.dumps(initial_profile(style_id))))

    # 表名を固定定義からSQL識別子へ変換する関数
    def table_sql(self, name):
        from psycopg import sql
        return sql.Identifier("app", TABLES[name])

    # 指定本人のレコードだけをSQLで読み出す関数
    @timed('db.read')
    # 処理内容を変更せず所要時間を計測する関数
    def records(self, name, user_id=None):
        from access_control import in_web_session, registration_in_progress, actor, require_owner
        if name != "daily_news" and in_web_session() and not registration_in_progress():
            user_id = user_id or actor()
            require_owner(user_id)
        from psycopg import sql
        from psycopg.rows import dict_row
        with self.connection() as conn:
            query = sql.SQL("SELECT {} FROM {}{}").format(
                sql.SQL(",").join(map(sql.Identifier, COLUMNS[name])), self.table_sql(name),
                sql.SQL(" WHERE user_id=%s") if user_id is not None else sql.SQL(""))
            query += sql.SQL(" ORDER BY source_ordinal,ingested_at,raw_row_id")
            with conn.cursor(row_factory=dict_row) as cursor:
                cursor.execute(query, (user_id,) if user_id is not None else ())
                return [application_record(r) for r in cursor.fetchall()]

    # DBの現在版ビューで本人確認・分類・版を一度に検証して値を返す関数
    @timed('db.current_values_read')
    # 処理内容を変更せず所要時間を計測する関数
    def current_values(self, user_id):
        from access_control import require_owner
        require_owner(user_id)
        from psycopg import sql
        from psycopg.rows import dict_row
        with self.connection() as conn:
            with conn.cursor(row_factory=dict_row) as cursor:
                cursor.execute(sql.SQL("SELECT {} FROM app.current_individual_values WHERE user_id=%s").format(
                    sql.SQL(",").join(map(sql.Identifier, COLUMNS["individual_values"]))), (user_id,))
                return [application_record(row) for row in cursor.fetchall()]

    # パラメーター化INSERTを実行する関数
    def insert(self, conn, table, data, suffix=None):
        from psycopg import sql
        schema, name = table.split(".")
        query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(sql.Identifier(schema, name),
            sql.SQL(",").join(map(sql.Identifier, data)), sql.SQL(",").join(sql.Placeholder() for _ in data))
        if suffix is not None:
            query += suffix
        conn.execute(query, tuple(data.values()))

    # 新規アプリ操作の原文を移行原本とは区別して追記監査する関数
    def provenance(self, conn, name, record, operation="insert"):
        batch_id, raw_id = uuid.uuid4(), uuid.uuid4()
        manifest = {"source_type": "streamlit_postgres", "operation": operation, "table": name,
                    "format_version": 1}
        if name == "users" and operation == "insert" and _registration.get():
            request = _registration.get()
            batch_id = uuid.uuid5(uuid.NAMESPACE_URL, "news-revision:registration:" + request)
            raw_id = uuid.uuid5(uuid.NAMESPACE_URL, "news-revision:registration-row:" + request)
            manifest["request_id"] = request
        self.insert(conn, "private.migration_batches", {
            "batch_id": batch_id, "manifest_json": json.dumps(manifest, ensure_ascii=False),
            "manifest_hash": hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest(), "report_json": "{}"})
        cells = [{"userEnteredValue": {"stringValue": text_value(record.get(k))}} for k in COLUMNS[name]]
        cells_text = json.dumps(cells, ensure_ascii=True)
        self.insert(conn, "private.migration_raw_rows", {"raw_row_id": raw_id, "batch_id": batch_id,
            "sheet_name": "streamlit:" + name, "row_number": 1,
            "headers_json": json.dumps(COLUMNS[name]), "cells_json": cells_text,
            "row_hash": hashlib.sha256(cells_text.encode()).hexdigest()})
        ordinal = conn.execute("SELECT COALESCE(MAX(source_ordinal),0)+1 FROM " + 'app."' + TABLES[name] + '"').fetchone()[0]
        return {"raw_row_id": raw_id, "import_batch_id": batch_id, "source_ordinal": ordinal}

    # 訂正IDの所有者を本文の捏造なしに関連付ける関数
    def correction_identity(self, conn, record, raw_id):
        from psycopg import sql
        self.insert(conn, "app.correction_identities", {"user_id": record["user_id"],
            "correction_id": record["correction_id"], "raw_row_id": raw_id}, sql.SQL(" ON CONFLICT DO NOTHING"))

    # 既存キーまたは追記イベントの再試行対象を検索する関数
    def existing(self, conn, name, record):
        from psycopg import sql
        from psycopg.rows import dict_row
        keys = KEYS.get(name)
        if name == "news_history":
            keys = ("user_id", "session_id", "news_id")
        elif name == "sessions":
            keys = ("user_id", "session_id", "recommended_news_id", "selected_news_id", "none_selected")
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(sql.SQL("SELECT * FROM {} WHERE {} ORDER BY source_ordinal").format(self.table_sql(name),
                sql.SQL(" AND ").join(sql.SQL("COALESCE({},'')=%s").format(sql.Identifier(k)) for k in keys)),
                tuple(text_value(record.get(k)) for k in keys))
            return cursor.fetchone()

    # 新規レコードを原本と関連投影ごと保存して同一内容の再試行を無害にする関数
    @timed('db.append')
    # 処理内容を変更せず所要時間を計測する関数
    def append(self, name, record):
        from access_control import require_owner
        if name != "daily_news":
            require_owner(record.get("user_id"), write=True)
        record = {k: text_value(record.get(k)) for k in COLUMNS[name]}
        with self.transaction() as conn:
            old = self.existing(conn, name, record)
            if old:
                ignored = {"created_at", "updated_at", "shown_at", "fetched_at", "pinecone_sync_status", "sync_error", "pinecone_record_id"}
                if name == "daily_news":
                    return application_record(old)
                for k in COLUMNS[name]:
                    if k not in ignored and text_value(old.get(k)) != record[k]:
                        raise ValueError("同じ記録IDで原本と異なる内容は保存できません。")
                return application_record(old)
            if name == "value_feedback":
                # UUIDが異なっても同じ研究用slotを二重登録しない。
                rows = self.records(name, record["user_id"])
                for row in rows:
                    if (str(row["correction_id"]), str(row["hypothesis_index"])) == (record["correction_id"], record["hypothesis_index"]):
                        if any(text_value(row.get(k)) != record[k] for k in ("ai_hypothesis", "user_rating", "user_correction")):
                            raise ValueError("保存済みの評価原本と再試行内容が異なります。")
                        return row
            # News presentations issue audit + projection INSERTs in a fixed
            # order. Pipeline their wire round trips without changing SQL,
            # savepoints, locking, per-row logging, or the outer atomic save.
            # fetchone() in provenance synchronizes before using the ordinal;
            # leaving the pipeline synchronizes errors before append returns.
            with conn.pipeline() if name == "news_history" else nullcontext():
                metadata = self.provenance(conn, name, record)
                if name in ("corrections", "value_feedback", "correction_evidence", "correction_revisions", "individual_values"):
                    self.correction_identity(conn, record, metadata["raw_row_id"])
                data = dict(record, **metadata)
                if name in ("news_history", "sessions", "daily_news"):
                    data["event_id"] = uuid.uuid4()
                self.insert(conn, "app." + TABLES[name], data)
                self.project(conn, name, record, metadata)
            return application_record(record)

    # 既存原本の不変性を確認し同期状態か明示編集の投影だけを更新する関数
    @timed('db.value_write')
    # 処理内容を変更せず所要時間を計測する関数
    def put_value(self, name, record, mutable=False):
        from access_control import require_owner
        require_owner(record.get("user_id"), write=True)
        from value_store import HEADERS, comparable_cell
        with self.transaction() as conn:
            old = self.existing(conn, name, record)
            if old is None:
                return self.append(name, record)
            old_app = application_record({k: old.get(k) for k in HEADERS[name]})
            if not mutable:
                ignored = {"created_at", "updated_at", "pinecone_sync_status", "sync_error", "pinecone_record_id"}
                comparison = dict(old_app)
                for field in HEADERS[name]:
                    if field in ("revision_id", "correction_revision_id") and not comparison.get(field):
                        from correction_types import initial_revision_id
                        comparison[field] = initial_revision_id(record["user_id"], record["correction_id"])
                    if field not in ignored and comparable_cell(field, comparison.get(field, "")) != comparable_cell(field, record.get(field, "")):
                        raise ValueError("原本と再試行内容が異なります。")
                return old_app
            allowed = ({"value_text", "confirmation_status", "updated_at", "latest_feedback_id"} if name == "common_values"
                       else {"pinecone_sync_status", "sync_error", "pinecone_record_id"})
            for k in HEADERS[name]:
                if k not in allowed and comparable_cell(k, old_app.get(k, "")) != comparable_cell(k, record.get(k, "")):
                    raise ValueError("不変の原本を同期処理で上書きすることはできません。")
            changes = {k: text_value(record.get(k)) for k in allowed if text_value(old.get(k)) != text_value(record.get(k))}
            if changes:
                self.provenance(conn, name, dict(old_app, **changes), "update_projection")
                self.update_columns(conn, name, old, changes)
                if name == "common_values":
                    self.common_head(conn, dict(old_app, **changes))
            return dict(old_app, **changes)

    # 物理行位置ではなく固定の原本UUIDを条件に列を更新する関数
    def update_columns(self, conn, name, old, changes):
        from access_control import require_owner
        if name != "daily_news":
            require_owner(old.get("user_id"), write=True)
        from psycopg import sql
        if changes:
            conn.execute(sql.SQL("UPDATE {} SET {} WHERE raw_row_id=%s").format(self.table_sql(name),
                sql.SQL(",").join(sql.SQL("{}=%s").format(sql.Identifier(k)) for k in changes)),
                (*changes.values(), old["raw_row_id"]))

    # 訂正の新規版・現在版を原本追記と同じトランザクションで保存する関数
    def correction_version(self, conn, name, record, metadata):
        from migration_tools.prepare import technical_id
        from correction_types import initial_revision_id, correction_type, input_kind
        uid, cid = record["user_id"], record["correction_id"]
        parent = conn.execute("""SELECT v.version_id,v.runtime_revision_id,v.sequence_no,v.effective_fields
            FROM app.correction_heads h JOIN app.correction_versions v ON v.version_id=h.current_version_id
            WHERE h.user_id=%s AND h.correction_id=%s FOR UPDATE OF h""", (uid, cid)).fetchone()
        if name == "correction_evidence":
            if parent:
                raise ValueError("訂正の初期原本は既に存在します。")
            revision = record.get("revision_id") or initial_revision_id(uid, cid)
            fields = dict(record, selected_type=record.get("selected_type") or "unknown",
                          final_type=correction_type(record), input_kind=input_kind(record),
                          revision_id=revision, revision_number=0,
                          updated_at=record.get("updated_at") or record.get("created_at", ""))
            parent_id, number = None, 0
        else:
            if not parent or parent[1] != record["parent_revision_id"]:
                raise ValueError("別の編集が保存されています。現在版を再読込してください。")
            number = int(record["revision_number"])
            if number != parent[2] + 1:
                raise ValueError("訂正の版番号が連続していません。")
            fields = json.loads(parent[3])
            for key in ("final_type", "user_corrected_text", "input_kind", "user_final_opinion", "user_reason",
                        "created_at", "updated_at", "revision_id", "revision_number", "confirmed_value"):
                if key != "created_at":
                    fields[key] = record.get(key, "")
            fields["has_user_correction"] = True
            correction_type(fields)
            input_kind(fields)
            revision, parent_id = record["revision_id"], parent[0]
        version_id = technical_id("version", uid, cid, revision)
        self.insert(conn, "app.correction_versions", {"version_id": version_id, "user_id": uid, "correction_id": cid,
            "runtime_revision_id": revision, "parent_version_id": parent_id, "sequence_no": number,
            "source_raw_row_id": metadata["raw_row_id"], "derived_initial": not bool(record.get("revision_id")),
            "effective_fields": json.dumps(fields, ensure_ascii=False)})
        if parent:
            conn.execute("UPDATE app.correction_heads SET current_version_id=%s,lock_version=lock_version+1 WHERE user_id=%s AND correction_id=%s",
                         (version_id, uid, cid))
        else:
            self.insert(conn, "app.correction_heads", {"user_id": uid, "correction_id": cid, "current_version_id": version_id})

    # 根拠の元版に対応する投影UUIDを取得する関数
    def evidence_version(self, conn, uid, cid, revision):
        row = conn.execute("SELECT version_id FROM app.correction_versions WHERE user_id=%s AND correction_id=%s AND runtime_revision_id=%s",
                           (uid, cid, revision or "")).fetchone()
        return row[0] if row else None

    # 共通候補の評価イベントと現在版の対応を検証して更新する関数
    def common_head(self, conn, record):
        uid, cid, feedback = record["user_id"], record["common_value_id"], record.get("latest_feedback_id")
        if not feedback:
            return
        row = conn.execute("SELECT common_feedback_id FROM app.common_value_feedback WHERE user_id=%s AND common_value_id=%s ORDER BY source_ordinal DESC LIMIT 1",
                           (uid, cid)).fetchone()
        if not row or row[0] != feedback:
            raise ValueError("共通価値観の評価履歴と現在状態が一致しません。")
        conn.execute("""INSERT INTO app.common_value_heads(user_id,common_value_id,latest_feedback_id) VALUES(%s,%s,%s)
            ON CONFLICT(user_id,common_value_id) DO UPDATE SET latest_feedback_id=EXCLUDED.latest_feedback_id,
            lock_version=app.common_value_heads.lock_version+1""", (uid, cid, feedback))

    # 原本と関連付けられた検索用投影を追加する関数
    def project(self, conn, name, record, metadata):
        if name in ("correction_evidence", "correction_revisions"):
            self.correction_version(conn, name, record, metadata)
        if name == "individual_values":
            uid, cid = record["user_id"], record["correction_id"]
            feedback = record.get("feedback_id") or None
            matched = conn.execute("SELECT feedback_id FROM app.value_feedback WHERE user_id=%s AND correction_id=%s AND feedback_id=%s",
                                   (uid, cid, feedback)).fetchone()
            status = ("matched" if matched else "no_reference" if not feedback
                      else "revision_derived" if feedback.startswith("revision-feedback-") else "unresolved_legacy_reference")
            self.insert(conn, "app.individual_value_feedback_links", {"user_id": uid,
                "individual_value_id": record["individual_value_id"], "legacy_feedback_id_raw": feedback,
                "matched_feedback_id": feedback if matched else None, "resolution_status": status})
            for position, evidence_id in enumerate(json.loads(record.get("evidence_ids") or "[]")):
                self.insert(conn, "app.individual_value_evidence", {"user_id": uid,
                    "individual_value_id": record["individual_value_id"], "source_position": position,
                    "correction_id": evidence_id, "version_id": self.evidence_version(conn, uid, evidence_id, record.get("correction_revision_id"))})
        if name == "common_values":
            contexts = {c["correction_id"]: c for c in json.loads(record.get("contexts") or "[]")}
            for position, cid in enumerate(json.loads(record.get("evidence_ids") or "[]")):
                context = contexts.get(cid, {})
                self.insert(conn, "app.common_value_evidence", {"user_id": record["user_id"],
                    "common_value_id": record["common_value_id"], "source_position": position, "correction_id": cid,
                    "version_id": self.evidence_version(conn, record["user_id"], cid, context.get("revision_id")),
                    "context_title": context.get("context_title"), "context_text": context.get("context_text")})
        if name in ("news_history", "daily_news") and record.get("news_id"):
            from psycopg import sql
            self.insert(conn, "app.news_articles", {"news_id": record["news_id"], "url": record.get("url") or None,
                "origin_raw_row_id": metadata["raw_row_id"]}, sql.SQL(" ON CONFLICT DO NOTHING"))
        if name in ("news_history", "sessions") and record.get("session_id"):
            from psycopg import sql
            self.insert(conn, "app.news_sessions", {"user_id": record["user_id"], "session_id": record["session_id"],
                "internal_session_id": uuid.uuid4(), "created_at_raw": record.get("created_at")}, sql.SQL(" ON CONFLICT DO NOTHING"))
            if name == "sessions":
                uid, sid = record["user_id"], record["session_id"]
                n = conn.execute("SELECT count(*) FROM app.news_selection_events WHERE user_id=%s AND session_id=%s", (uid, sid)).fetchone()[0]
                conn.execute("""INSERT INTO app.news_selection_resolutions(user_id,session_id,event_count,resolution_status)
                    VALUES(%s,%s,%s,%s) ON CONFLICT(user_id,session_id) DO UPDATE
                    SET event_count=EXCLUDED.event_count,resolution_status=EXCLUDED.resolution_status""",
                    (uid, sid, n, "unique" if n == 1 else "ambiguous_history"))
                if n == 1:
                    event = conn.execute("SELECT event_id FROM app.news_selection_events WHERE user_id=%s AND session_id=%s", (uid, sid)).fetchone()[0]
                    self.insert(conn, "app.news_session_heads", {"user_id": uid, "session_id": sid, "selection_event_id": event})


class PostgresTable:
    # 仮想列配列を持つPostgreSQL表を初期化する関数
    def __init__(self, database, name):
        self.database, self.name = database, name

    # 既存の列順に合わせて読取レコードを返す関数
    def get_all_records(self):
        return self.database.records(self.name)

    # レコードを固定列順の二次元配列に変換する関数
    def get_all_values(self):
        return [COLUMNS[self.name]] + [[text_value(r.get(c)) for c in COLUMNS[self.name]] for r in self.get_all_records()]

    # 列見出しを含む特定列を返す関数
    def col_values(self, column):
        return [r[column - 1] for r in self.get_all_values()]

    # 既存処理が使う見出しかレコード位置を返す関数
    def row_values(self, number):
        if number == 1:
            return list(COLUMNS[self.name])
        return self.get_all_values()[number - 1]

    # 位置指定の行配列をPostgreSQLへ保存する関数
    def append_row(self, row, **kwargs):
        return self.database.append(self.name, dict(zip(COLUMNS[self.name], row)))

    # 複数行の保存を一括トランザクションにする関数
    def append_rows(self, rows, **kwargs):
        with self.database.transaction():
            return [self.append_row(r) for r in rows]

    # プロフィールの明示更新だけを固定UUID条件で反映する関数
    def update(self, range_name, values, **kwargs):
        if self.name != "users" or not re.fullmatch(r"C\d+:L\d+", range_name) or len(values) != 1 or len(values[0]) != 10:
            raise ValueError("位置指定による原本更新は許可されていません。")
        from psycopg.rows import dict_row
        number = int(re.search(r"\d+", range_name)[0]) - 2
        with self.database.transaction() as conn:
            with conn.cursor(row_factory=dict_row) as cursor:
                from access_control import in_web_session, registration_in_progress, actor, require_owner
                if in_web_session() and not registration_in_progress():
                    require_owner(actor(), write=True)
                    cursor.execute("SELECT * FROM app.participants WHERE user_id=%s FOR UPDATE", (actor(),))
                else:
                    cursor.execute("SELECT * FROM app.participants ORDER BY source_ordinal,ingested_at,raw_row_id OFFSET %s LIMIT 1 FOR UPDATE", (number,))
                old = cursor.fetchone()
            if not old:
                raise ValueError("ユーザーが見つかりません。")
            changes = {k: text_value(v) for k, v in zip(COLUMNS["users"][2:], values[0])}
            self.database.provenance(conn, "users", dict(old, **changes), "profile_edit")
            self.database.update_columns(conn, "users", old, changes)
