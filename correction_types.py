"""本人の選択だけで訂正種類を扱い、原本と現在版を分離する。"""
from performance_metrics import timed
from value_models import now_iso, stable_id

CORRECTION_TYPES = {"value": "価値観・判断基準", "style": "話し方・言葉遣い", "content": "発言内容・知識・経験"}
NEWS_OPINION_TYPE = "news_opinion"
TYPE_HELP = {"value": "考え方、重視すること、判断の優先順位", "style": "口調、表現、言葉の選び方", "content": "具体的な意見、事実、知識、経験"}


# 未分類の旧データをunknownとして扱う関数
def correction_type(record):
    value = record.get("final_type") or "unknown"
    if value == NEWS_OPINION_TYPE:
        if record.get("source_type") != "news":
            raise ValueError("ニュース意見の入力経路はsource_type=newsに限ります。")
        return value
    if value not in (*CORRECTION_TYPES, "unknown"):
        raise ValueError("本人が選択した訂正種類が不正です。")
    return value


# 対話のvalue訂正と専用ニュース意見経路の価値観評価を許可する関数
def allows_value_feedback(record):
    if record.get("final_type") == NEWS_OPINION_TYPE:
        return record.get("source_type") == "news"
    return correction_type(record) == "value"


# 訂正文と修正指示を区別する関数
def input_kind(record):
    kind = record.get("input_kind") or ("instruction" if correction_type(record) == "style" else "replacement")
    if kind not in ("instruction", "replacement"):
        raise ValueError("訂正の入力形式が不正です。")
    return kind


# 初期版の識別子を安定して生成する関数
def initial_revision_id(user_id, correction_id):
    return stable_id("cr", user_id, correction_id, "initial")


# 元の発言に修正指示を混ぜず有効な対話文を返す関数
def effective_message_text(message):
    if message.get("is_corrected") and message.get("correction_text") and input_kind(message) == "replacement":
        return message["correction_text"]
    return message.get("content", "")


# セッション訂正の最後の版だけを取得する関数
def latest_session_corrections(corrections):
    latest = {}
    for index, row in enumerate(corrections):
        latest[row.get("msg_id") or f"unlinked_{index}"] = row
    return list(latest.values())


# 原本と追記履歴から本人の現在有効な版を構成する関数
def effective_corrections(store, user_id):
    roots = {}
    for row in store.rows("correction_evidence", user_id):
        row = dict(row)
        row["selected_type"] = row.get("selected_type") or "unknown"
        row["final_type"] = correction_type(row)
        row["input_kind"] = input_kind(row)
        row["updated_at"] = row.get("updated_at") or row.get("created_at", "")
        row["revision_id"] = row.get("revision_id") or initial_revision_id(user_id, row["correction_id"])
        row["revision_number"] = 0
        roots[row["correction_id"]] = row
    for revision in store.rows("correction_revisions", user_id):
        cid = revision["correction_id"]
        if cid not in roots or revision["parent_revision_id"] != roots[cid]["revision_id"]:
            raise ValueError("訂正の版履歴が分岐または欠損しています。現在版を確認するまで使用しません。")
        root = roots[cid]
        for key in ("final_type", "user_corrected_text", "input_kind", "user_final_opinion", "user_reason", "updated_at", "revision_id", "revision_number", "confirmed_value"):
            root[key] = revision[key]
        root["has_user_correction"] = True
        correction_type(root)
        input_kind(root)
    return roots


# 検索レコードが原本の現在版と一致するか検証する関数
def is_current_record(record, current):
    root = current.get(str(record.get("correction_id", "")))
    if root is None:
        return False
    revision = record.get("correction_revision_id") or record.get("revision_id")
    return (revision == root["revision_id"] and record.get("user_id") == root["user_id"])


# 新しい訂正内容と本人の分類を履歴へ追記して同期する関数
@timed('correction.revise')
# 処理内容を変更せず所要時間を計測する関数
def revise_correction(user_id, correction_id, final_type, corrected_text, *, expected_revision_id,
                      input_form="replacement", confirmed_value=False, store=None):
    from value_store import ValueStore, STORE_LOCK
    from value_models import individual_from_feedback
    if final_type not in CORRECTION_TYPES or not isinstance(corrected_text, str) or not corrected_text.strip():
        raise ValueError("訂正種類と訂正内容を入力してください。")
    input_kind({"final_type": final_type, "input_kind": input_form})
    store = store or ValueStore()
    with STORE_LOCK, store.transaction():
        current = effective_corrections(store, user_id)
        root = current.get(correction_id)
        if root is None:
            raise ValueError("本人の訂正原本が見つかりません。")
        unchanged = (root["revision_id"] == expected_revision_id and root["final_type"] == final_type
                and root["user_corrected_text"] == corrected_text and root["input_kind"] == input_form
                and str(root.get("confirmed_value", False)).lower() == str(confirmed_value).lower())
        revision_id = root["revision_id"] if unchanged else stable_id(
            "cr", user_id, correction_id, expected_revision_id, final_type, corrected_text, input_form, confirmed_value)
        if not unchanged:
            if root["revision_id"] != expected_revision_id:
                if root["revision_id"] != revision_id:
                    raise ValueError("別の編集が保存されています。現在版を再読込してください。")
            else:
                timestamp = now_iso()
                row = dict(revision_id=revision_id, correction_id=correction_id, user_id=user_id,
                    parent_revision_id=expected_revision_id, revision_number=int(root["revision_number"])+1,
                    selected_type=root["selected_type"], final_type=final_type, user_corrected_text=corrected_text,
                    input_kind=input_form, user_final_opinion=corrected_text if input_form == "replacement" else "",
                    user_reason=root.get("user_reason", ""), created_at=timestamp, updated_at=timestamp,
                    confirmed_value=bool(confirmed_value), schema_version="2")
                store.stage("correction_revisions", row)
            root = effective_corrections(store, user_id)[correction_id]
            if final_type == "value" and confirmed_value:
                item = {"hypothesis_index": 0, "ai_hypothesis": "", "user_rating": "", "user_correction": corrected_text,
                        "feedback_id": stable_id("revision-feedback", user_id, revision_id), "created_at": root["updated_at"]}
                value = individual_from_feedback(item, root)
                store.stage("individual_values", value)
        from correction_jobs import deferred_enabled, enqueue_revision, validate_deferred_configuration
        if deferred_enabled():
            validate_deferred_configuration()
            report = enqueue_revision(store, root)
            return {"revision_id": revision_id, "sync": report}
    # 原本をCOMMITした後に同期する。外部APIの失敗で編集履歴を失わない。
    report = store.sync(user_id)
    return {"revision_id": revision_id, "sync": report}
