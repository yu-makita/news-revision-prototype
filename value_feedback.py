# -*- coding: utf-8 -*-
"""ニュースと対話の価値観フィードバックを既存形式で組み立てる。"""
from performance_metrics import timed

from pinecone_client import save_memory

from value_models import RATINGS


# 仮説評価の未入力と訂正の不足を検証する関数
def validate_value_feedback(feedback_items):
    if not isinstance(feedback_items, list):
        raise ValueError("価値観の評価は配列で指定してください。")
    seen_indices = set()
    for item in feedback_items:
        if not isinstance(item, dict):
            raise ValueError("価値観の評価項目が不正です。")
        index = item.get("hypothesis_index")
        if type(index) is not int or index < 1 or index in seen_indices:
            raise ValueError("仮説番号は重複しない正の整数にしてください。")
        seen_indices.add(index)
        if not isinstance(item.get("user_correction", ""), str):
            raise ValueError("訂正・補足は文章で入力してください。")
        rating = item.get("user_rating")
        if rating not in RATINGS:
            raise ValueError("すべての価値観・判断傾向を評価してください。")
        if rating in ("一部合っている", "違う") and not item.get("user_correction", "").strip():
            raise ValueError("「一部合っている」「違う」の項目には訂正・補足を入力してください。")
        if not isinstance(item.get("ai_hypothesis"), str) or not item["ai_hypothesis"].strip():
            raise ValueError("価値観の仮説が不正です。")


# 両モードの価値観を既存の文章構成とメタデータで生成する関数
def build_value_feedback_records(
    *, correction_id, session_id, source, context_title, feedback_items,
    user_added="", ai_difference_reason="", user_final_difference_reason="",
    news_id="", extra_metadata=None,
):
    if source not in ("news", "dialogue") or not correction_id or not session_id:
        raise ValueError("価値観の保存に必要な識別情報がありません。")
    if any(not isinstance(value, str) for value in (
        user_added, ai_difference_reason, user_final_difference_reason,
    )):
        raise ValueError("価値観と訂正理由は文章で指定してください。")
    validate_value_feedback(feedback_items)
    metadata = dict(extra_metadata or {})
    metadata.update({
        "correction_id": str(correction_id),
        "session_id": str(session_id),
        "news_id": str(news_id or ""),
        "source": source,
        "context_title": str(context_title),
        "ai_difference_reason": ai_difference_reason,
        "user_final_difference_reason": user_final_difference_reason,
    })
    context_label = "評価したニュース" if source == "news" else "評価した対話テーマ"
    records = []
    for item in feedback_items:
        rating = item["user_rating"]
        if rating == "判断できない":
            continue
        hypothesis = item["ai_hypothesis"].strip()
        correction = item.get("user_correction", "").strip() if rating in ("一部合っている", "違う") else ""
        status = {"合っている": "supported", "一部合っている": "modified", "違う": "rejected"}[rating]
        # 否定されたAI仮説と本人の訂正文は別項目に保持する。
        confirmed_value = hypothesis if status == "supported" else correction
        record_metadata = dict(metadata)
        record_metadata.update({
            "hypothesis_index": str(item["hypothesis_index"]),
            "user_rating": rating,
            "feedback_source": "ai_hypothesis",
            "ai_hypothesis": hypothesis,
            "user_correction": correction,
            "feedback_status": status,
            "hypothesis_supported": status == "supported",
            "user_confirmed_value": confirmed_value,
            "value_origin": "ai_hypothesis" if status == "supported" else "user_correction",
            "training_eligible": status in ("supported", "modified") and bool(confirmed_value),
        })
        records.append({
            "memory_id": f"value-feedback-{correction_id}-{item['hypothesis_index']}",
            "text": (
                "【本人による価値観・判断傾向の評価】\n"
                f"AIの仮説：{hypothesis}\n"
                f"本人の評価：{rating}\n"
                "【本人による訂正・補足】\n"
                f"{correction or '訂正なし'}\n\n"
                f"【{context_label}】\n{context_title}"
            ),
            "metadata": record_metadata,
        })
    if user_added.strip():
        record_metadata = dict(metadata)
        record_metadata.update({
            "hypothesis_index": "0", "user_rating": "", "ai_hypothesis": "",
            "user_correction": "", "feedback_source": "user_added",
            "feedback_status": "user_added", "hypothesis_supported": False,
            "user_confirmed_value": user_added.strip(), "training_eligible": True,
            "value_origin": "user_added",
        })
        records.append({
            "memory_id": f"value-feedback-{correction_id}-user-added",
            "text": (
                "【本人が自発的に追加した価値観・判断傾向】\n"
                f"{user_added.strip()}\n\n【{context_label}】\n{context_title}"
            ),
            "metadata": record_metadata,
        })
    return records


# 組み立て済みの価値観をログイン本人のNamespaceに保存する関数
@timed('values.feedback_persist')
# 処理内容を変更せず所要時間を計測する関数
def save_value_feedback_records(user_id, records):
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("保存先のユーザーIDがありません。")
    for record in records:
        save_memory(
            memory_id=record["memory_id"], user_id=user_id,
            memory_type="value_feedback", text=record["text"],
            metadata=record["metadata"],
        )


# 条件付きで非表示になる入力を再実行後も保持する関数
def preserve_feedback_inputs(prefixes):
    import streamlit as st

    # ウィジェットの自動削除から入力値を切り離して保持する。
    for key in list(st.session_state):
        if key.startswith(prefixes):
            st.session_state[key] = st.session_state[key]
