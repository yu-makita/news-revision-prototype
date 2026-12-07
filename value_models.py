"""原文と確認状態を区別する価値観スキーマ（外部接続なし）。"""
import hashlib
import json
import unicodedata
import uuid
from datetime import datetime, timezone

SCHEMA_VERSION = "2"
RATINGS = ("合っている", "一部合っている", "違う", "判断できない")
RATING_CODES = dict(zip(RATINGS, ("supported", "modified", "rejected", "uncertain")))
USABLE_STATUSES = ("confirmed", "confirmed_user_text")


# UTCの記録時刻を生成する関数
def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


# 内容から安定した識別子を生成する関数
def stable_id(kind, *parts):
    text = json.dumps(parts, ensure_ascii=False, sort_keys=True)
    return kind + "-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


# 既存の評価表記を正規化してコードに変換する関数
def rating_code(rating):
    normalized = unicodedata.normalize("NFKC", str(rating or "")).strip()
    return RATING_CODES.get(normalized, "unrated")


# 既存の8列と同じフィードバック識別子を生成する関数
def feedback_id(user_id, correction_id, hypothesis_index):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
        f"value-feedback:{user_id}:{correction_id}:{hypothesis_index}"))


# 本人の具体的な選択と訂正原文を構造化する関数
def correction_record(*, user_id, correction_id, source_type, session_id,
                      context_title, context_text, original_ai_text,
                      user_corrected_text, user_reason="", **extra):
    if not user_id or not correction_id or source_type not in ("news", "dialogue"):
        raise ValueError("訂正の識別情報が不正です。")
    from correction_types import correction_type, input_kind, initial_revision_id
    record = dict(extra, source_type=source_type)
    record["selected_type"] = extra.get("selected_type") or "unknown"
    record["final_type"] = extra.get("final_type") or "unknown"
    if record["selected_type"] not in ("value", "style", "content", "unknown"):
        raise ValueError("最初の訂正種類が不正です。")
    correction_type(record)
    record["input_kind"] = input_kind(record)
    record["revision_id"] = extra.get("revision_id") or initial_revision_id(user_id, correction_id)
    record["updated_at"] = extra.get("updated_at") or extra.get("created_at") or now_iso()
    record.update(user_id=user_id, correction_id=correction_id,
        source_type=source_type, session_id=session_id, context_title=context_title,
        context_text=context_text, original_ai_text=original_ai_text,
        user_corrected_text=user_corrected_text, user_reason=user_reason,
        created_at=extra.get("created_at") or now_iso(), schema_version=SCHEMA_VERSION)
    record["updated_at"] = extra.get("updated_at") or record["created_at"]
    return record


# 評価履歴から未一般化の個別価値観を生成する関数
def individual_from_feedback(feedback, correction):
    from correction_types import initial_revision_id
    uid, cid = correction["user_id"], correction["correction_id"]
    if feedback.get("user_id", uid) != uid or feedback.get("correction_id", cid) != cid:
        raise ValueError("フィードバックと訂正の所有者・根拠が一致しません。")
    hypothesis = str(feedback.get("ai_hypothesis", ""))
    user_text = str(feedback.get("user_correction", ""))
    code = rating_code(feedback.get("user_rating"))
    added = str(feedback.get("hypothesis_index")) == "0" and not hypothesis.strip() and code == "unrated"
    if added:
        status, text, origin = "confirmed_user_text", user_text, "user_added"
    elif code == "supported":
        status, text, origin = "confirmed", hypothesis, "supported_hypothesis"
    elif code == "modified":
        status, text, origin = ("confirmed_user_text" if user_text.strip() else "pending"), user_text, "user_correction"
    elif code == "rejected":
        status, text, origin = "rejected", "", "rejected_hypothesis"
    else:
        status, text, origin = ("uncertain" if code == "uncertain" else "pending"), "", "ai_hypothesis"
    if not text.strip() and status in USABLE_STATUSES:
        status = "pending"
    fid = feedback.get("feedback_id") or feedback_id(uid, cid, feedback["hypothesis_index"])
    timestamp = feedback.get("created_at") or correction.get("created_at") or now_iso()
    return dict(individual_value_id=stable_id("iv", uid, fid), user_id=uid,
        feedback_id=fid, correction_id=cid, source_type=correction["source_type"],
        context_title=correction.get("context_title", ""), context_text=correction.get("context_text", ""),
        ai_hypothesis=hypothesis, user_rating=str(feedback.get("user_rating", "")),
        user_correction=user_text, value_text=text, condition_text="", condition_status="unspecified",
        evidence_ids=[cid], confirmation_status=status, value_origin=origin,
        original_confirmation_status=status, generalized_text="", generalization_status="not_generated",
        created_at=timestamp, updated_at=timestamp, schema_version=SCHEMA_VERSION,
        correction_revision_id=correction.get("revision_id") or initial_revision_id(uid, cid),
        final_type=correction.get("final_type") or "unknown")


# 確認済みの値と状況のみを検索用文章にする関数
def searchable_text(record, kind):
    if kind == "individual_values":
        if record.get("confirmation_status") not in USABLE_STATUSES:
            raise ValueError("未確認の個別価値観は検索登録できません。")
        return (f"【訂正種類】{record.get('final_type') or 'unknown'} / 入力形式:{record.get('input_kind', 'replacement')}\n"
            f"【状況】{record.get('context_title', '')}\n{record.get('context_text', '')}\n"
                f"【本人確認済み個別価値観】{record['value_text']}\n"
                f"【条件】{record.get('condition_text') or '未特定（他の状況へ自動適用しない）'}")
    from news_feedback import feedback_text
    return (f"【状況】{record.get('context_title', '')}\n{record.get('context_text', '')}\n"
            f"【本人の選択】{record.get('selected_opinion_text', '')}\n"
            f"【本人の訂正原文】{record.get('user_corrected_text', '')}\n"
            f"【本人が確認した最終意見】{record.get('user_final_opinion', '')}\n"
            f"【本人の理由】{record.get('user_reason', '')}"
            + feedback_text(record.get("participant_feedback")))
