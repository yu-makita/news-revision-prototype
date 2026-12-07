"""本人の種類選択とPostgreSQLの原本・現在版を優先するRAG境界。"""
from performance_metrics import timed
import re
from pinecone_client import search_memories, response_dict
from value_models import SCHEMA_VERSION, USABLE_STATUSES, rating_code, searchable_text
from value_learning import schema_enabled, confirmed_common_values
from value_store import ValueStore
from correction_types import effective_corrections, is_current_record, correction_type, allows_value_feedback, NEWS_OPINION_TYPE


# 検索応答から本人のレコードだけを抽出する関数
def own_hits(response, user_id):
    return [hit for hit in response_dict(response).get("result", {}).get("hits", [])
            if hit.get("fields", {}).get("user_id") == user_id]


# 旧評価履歴の文章だけでは種類と現在版を確定しない関数
def legacy_value_text(fields):
    if fields.get("final_type") != "value":
        return ""
    code = rating_code(fields.get("user_rating"))
    if code == "supported":
        return str(fields.get("ai_hypothesis") or "")
    if code == "modified" or fields.get("feedback_source") == "user_added":
        return str(fields.get("user_correction") or fields.get("user_confirmed_value") or "")
    return ""


# 現在版だけの具体的訂正・個別価値観・共通価値観を取得する関数
@timed('rag.retrieve')
# 処理内容を変更せず所要時間を計測する関数
def fetch_value_rag(user_id, topic_text, top_k=5, include_corrections=True, store=None):
    result = {"topic_memories": [], "individual_values": [], "common_values": [], "general_values": [], "style_instructions": []}
    if not schema_enabled():
        return result
    store = store or ValueStore()
    current = effective_corrections(store, user_id)
    from news_feedback import feedback_by_correction, with_feedback
    feedbacks = feedback_by_correction(store,user_id)
    from postgres_storage import PostgresDatabase
    authoritative = ({r["individual_value_id"]: r for r in store.spreadsheet.current_values(user_id)}
                     if isinstance(store.spreadsheet, PostgresDatabase) else None)
    if topic_text.strip() and include_corrections and top_k > 0:
        seen = set()
        for kind in ("correction", "dialogue_correction", "style_correction"):
            hits = own_hits(search_memories(user_id, topic_text, memory_type=kind, top_k=top_k * 2), user_id)
            for hit in hits:
                fields = hit["fields"]
                cid = str(fields.get("correction_id", ""))
                if str(fields.get("schema_version")) != SCHEMA_VERSION or cid in seen or not is_current_record(fields, current):
                    continue
                root = with_feedback(current[cid],feedbacks)
                final_type = correction_type(root)
                if final_type == "unknown":
                    continue
                seen.add(cid)
                memory = f"【出典:{cid} / 版:{root['revision_id']} / 種類:{final_type}】\n" + searchable_text(root, "correction_evidence")
                if final_type == "style":
                    result["style_instructions"].append(memory + "\nこれは話し方の参考・修正指示であり本人の発言履歴ではない。")
                else:
                    result["topic_memories"].append(memory)
    if topic_text.strip() and top_k > 0:
        hits = own_hits(search_memories(user_id, topic_text, memory_type="individual_value", top_k=top_k * 2,
            metadata_filter={"$and": [{"schema_version": {"$eq": SCHEMA_VERSION}},
                {"$or": [{"final_type": {"$eq": "value"}},
                    {"$and": [{"source_type": {"$eq": "news"}}, {"final_type": {"$eq": NEWS_OPINION_TYPE}}]}]}, {"confirmation_status": {"$in": list(USABLE_STATUSES)}}]}), user_id)
        for hit in hits:
            f = hit["fields"]
            if authoritative is not None:
                saved = authoritative.get(f.get("individual_value_id"))
                if (saved is None or saved.get("correction_id") != f.get("correction_id")
                        or saved.get("correction_revision_id") != f.get("correction_revision_id")):
                    continue
                # ベクトル側の古い確認状態や本文より、DBにある本人の原本を採用する。
                f = saved
            if (str(f.get("schema_version")) != SCHEMA_VERSION or not allows_value_feedback(f)
                    or not is_current_record(f, current) or not allows_value_feedback(current[f["correction_id"]])
                    or f.get("confirmation_status") not in USABLE_STATUSES or not f.get("value_text")):
                continue
            result["individual_values"].append(f"【出典:{f.get('individual_value_id', '')} / 版:{current[f['correction_id']]['revision_id']} / 状態:{f['confirmation_status']}】\n"
                f"状況:{f.get('context_title', '')} {f.get('context_text', '')}\n価値観:{f['value_text']}\n条件:{f.get('condition_text') or '未特定。状況が違えば適用しない'}")
        # 旧value_feedbackを本文だけで再採用しない。未分類8件も原本はそのまま残す。
    for row in confirmed_common_values(user_id, store=store):
        result["common_values"].append(f"【出典:{row['common_value_id']} / 状態:{row['confirmation_status']}】\n"
            f"価値観:{row['value_text']}\n適用範囲:{row['contexts']}\n根拠:{row['evidence_ids']}")
    result["general_values"] = list(result["common_values"])
    return result
