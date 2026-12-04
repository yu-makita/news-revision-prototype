"""訂正完了時の個別価値観保存と共通価値観候補の本人確認。"""
from performance_metrics import Span, timed
import json
import os
from value_models import (SCHEMA_VERSION, RATINGS, USABLE_STATUSES, rating_code,
                          stable_id, now_iso, individual_from_feedback)
from value_store import ValueStore, atomic_value_operation
from correction_types import correction_type, effective_corrections, is_current_record, allows_value_feedback, NEWS_OPINION_TYPE


# 明示的に有効化された新スキーマか確認する関数
def schema_enabled():
    return os.getenv("VALUE_SCHEMA_V2_ENABLED", "").strip().lower() in ("1", "true", "yes")


# 訂正原本と全評価を保存して検索用データを同期する関数
@timed('values.individual.persist')
# 処理内容を変更せず所要時間を計測する関数
def persist_learning(correction, feedback_items, user_added="", store=None):
    store = store or ValueStore()
    from correction_jobs import deferred_enabled, enqueue_revision
    deferred = deferred_enabled()
    if deferred:
        from correction_jobs import validate_deferred_configuration
        validate_deferred_configuration()
    with store.transaction():
        persisted = store.stage("correction_evidence", correction)
        # 再試行時の時刻を原本に合わせる。
        correction = dict(correction, created_at=persisted["created_at"])
        items = list(feedback_items) if allows_value_feedback(correction) else []
        if allows_value_feedback(correction) and user_added.strip():
            items.append({"hypothesis_index": 0, "ai_hypothesis": "", "user_rating": "", "user_correction": user_added})
        from postgres_storage import PostgresDatabase
        if isinstance(store.spreadsheet, PostgresDatabase):
            history = store.spreadsheet.records("value_feedback", correction["user_id"])
        else:
            from gspread.exceptions import WorksheetNotFound
            try:
                history = store.spreadsheet.worksheet("value_feedback").get_all_records()
            except WorksheetNotFound:
                history = []
        for item in items:
            item = dict(item)
            # 過去にUUID4等で作られた評価IDも、実際の8列の原本IDを引き継ぐ。
            saved_feedback = next((r for r in reversed(history)
                if str(r.get("user_id", "")) == correction["user_id"]
                and str(r.get("correction_id", "")) == correction["correction_id"]
                and str(r.get("hypothesis_index", "")) == str(item["hypothesis_index"])), None)
            if saved_feedback:
                if any(str(saved_feedback.get(k, "")) != str(item.get(k, ""))
                       for k in ("ai_hypothesis", "user_rating", "user_correction")):
                    raise ValueError("既存の評価原本と個別価値観の内容が一致しません。")
                item["feedback_id"] = saved_feedback["feedback_id"]
                item["created_at"] = saved_feedback.get("created_at", "")
            with Span('values.individual.db_save'):
                store.stage("individual_values", individual_from_feedback(item, correction))
        if deferred:
            return enqueue_revision(store, persisted)
    report = store.sync(correction["user_id"])
    if report["failed"]:
        raise RuntimeError("PostgreSQLの原本は保存済みです。検索用データの同期を再試行してください: " + json.dumps(report["errors"], ensure_ascii=False))
    return report


# ニュースの選択・訂正原文・確認済み最終文章を分離して保存する関数
@timed('news.correction_persist')
# 処理内容を変更せず所要時間を計測する関数
def persist_news_learning(*, user_id, correction_id, session_id, news, prediction,
                          response, review, final_opinion, final_reason, feedback_items,
                          user_added="", store=None):
    from value_models import correction_record
    raw = response.get("correction_text", "")
    edited = final_opinion != review["user_opinion"]
    selected_id = str(response["selected_opinion_id"])
    record = correction_record(user_id=user_id, correction_id=correction_id, source_type="news",
        session_id=session_id, news_id=str(news.get("news_id", "")), context_title=news.get("title", ""),
        context_text=news.get("ai_summary") or news.get("summary", ""),
        original_ai_text=prediction.get("predicted_opinion_text", ""),
        user_corrected_text=raw or (final_opinion if edited else ""),
        user_reason=final_reason if final_reason != review["difference_reason"] else "",
        selected_opinion_id=selected_id, selected_opinion_text=response.get("selected_opinion_text", ""),
        has_user_correction=bool(raw.strip() or edited),
        prediction_matched=(str(prediction.get("predicted_opinion_id")) == selected_id and selected_id != "none"),
        user_final_opinion=final_opinion, ai_difference_reason=review["difference_reason"],
        user_final_difference_reason=final_reason,
        # 訂正種類の本人選択ではなく、専用の意見選択経路を明示する。
        selected_type="unknown", final_type=NEWS_OPINION_TYPE, input_kind="replacement")
    return persist_learning(record, feedback_items, user_added, store)


# 共通候補抽出用に原文の根拠をユーザーごとに整理する関数
@timed('values.common.evidence_read')
# 処理内容を変更せず所要時間を計測する関数
def collect_common_evidence(store, user_id):
    evidence = {}
    current = effective_corrections(store, user_id)
    for row in current.values():
        if not allows_value_feedback(row):
            continue
        if row.get("has_user_correction") not in (True, "TRUE", "True", "true"):
            continue
        text = str(row.get("user_corrected_text", ""))
        if text.strip():
            evidence[row["correction_id"]] = {"correction_id": row["correction_id"],
                "context_title": row.get("context_title", ""), "context_text": row.get("context_text", ""),
                "original_user_text": text, "individual_values": [], "revision_id": row["revision_id"]}
    for row in store.rows("individual_values", user_id):
        if (row.get("confirmation_status") not in USABLE_STATUSES
                or not is_current_record(row, current)
                or not allows_value_feedback(current[row["correction_id"]])):
            continue
        cid = row["correction_id"]
        entry = evidence.setdefault(cid, {"correction_id": cid, "context_title": row.get("context_title", ""),
            "context_text": row.get("context_text", ""), "original_user_text": "", "individual_values": [], "revision_id": current[cid]["revision_id"]})
        entry["individual_values"].append({"id": row["individual_value_id"], "value_text": row["value_text"],
                                            "condition_text": row.get("condition_text", "")})
    return evidence


# 複数の独立した訂正を根拠とする未確認共通価値観候補を生成する関数
@timed('values.common.extract_save')
# 処理内容を変更せず所要時間を計測する関数
def generate_common_candidates(user_id, store=None, llm_fn=None):
    store = store or ValueStore()
    evidence = collect_common_evidence(store, user_id)
    if len(evidence) < 2:
        return []
    extraction_key = stable_id("extract", user_id, evidence)
    existing = store.rows("common_values", user_id)
    if any(row.get("extraction_key") == extraction_key for row in existing):
        return []
    if llm_fn is None:
        from llm import call_llm
        llm_fn = call_llm
    schema = {"type": "object", "properties": {"candidates": {"type": "array", "items": {
        "type": "object", "properties": {"value_text": {"type": "string"},
        "evidence_ids": {"type": "array", "items": {"type": "string", "enum": list(evidence)}}},
        "required": ["value_text", "evidence_ids"], "additionalProperties": False}}},
        "required": ["candidates"], "additionalProperties": False}
    prompt = ("複数の本人の訂正・確認済み個別価値観から繰り返し現れる判断基準を最大3件抽出してください。"
        "異なる訂正IDが2件以上必要です。同じ訂正の複数仮説を別の根拠と数えないこと。"
        "状況で判断が違うものを統合せず、適用範囲をvalue_textに明記してください。"
        "共通性がなければ空配列。全て本人未確認の候補です。既存候補の言い換えは作らないこと。\n"
        + json.dumps({"evidence": evidence, "existing_candidates": [r["ai_value_text"] for r in existing]}, ensure_ascii=False))
    result = json.loads(llm_fn(prompt=prompt, json_schema=schema, temperature=0.2, max_completion_tokens=2500, thinking_level="medium"))
    if not isinstance(result, dict) or set(result) != {"candidates"} or not isinstance(result["candidates"], list) or len(result["candidates"]) > 3:
        raise ValueError("共通価値観の出力形式が不正です。")
    candidates = []
    for item in result["candidates"]:
        if not isinstance(item, dict) or set(item) != {"value_text", "evidence_ids"}:
            raise ValueError("共通価値観候補の項目が不正です。")
        ids = item["evidence_ids"]
        if not isinstance(ids, list) or any(not isinstance(i, str) or i not in evidence for i in ids) or len(set(ids)) < 2 or len(set(ids)) != len(ids):
            raise ValueError("共通価値観の根拠は本人の異なる訂正2件以上が必要です。")
        text = item["value_text"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("共通価値観候補が空です。")
        timestamp = now_iso()
        row = dict(common_value_id=stable_id("cv", user_id, text.strip(), sorted(ids)), user_id=user_id,
            value_text=text.strip(), ai_value_text=text.strip(), contexts=[{
                "correction_id": i, "context_title": evidence[i]["context_title"], "context_text": evidence[i]["context_text"], "revision_id": evidence[i]["revision_id"]} for i in ids],
            evidence_ids=sorted(ids), evidence_count=len(ids), confirmation_status="pending",
            created_at=timestamp, updated_at=timestamp, extraction_key=extraction_key, schema_version=SCHEMA_VERSION)
        candidates.append(row)
    # 全件の内容を検証してから保存する。既存の本人評価は上書きしない。
    existing_ids = {r["common_value_id"] for r in existing}
    with store.transaction():
        for row in candidates:
            if row["common_value_id"] not in existing_ids:
                with Span('values.common.db_save'):
                    store.put("common_values", row)
    return candidates


# 共通候補への本人の評価履歴と現在の確認状態を保存する関数
@timed('values.common.confirm_save')
@atomic_value_operation
# 対象のデータ操作を実行する関数
def confirm_common_value(user_id, common_value_id, rating, correction="", store=None):
    store = store or ValueStore()
    row = next((r for r in store.rows("common_values", user_id) if r["common_value_id"] == common_value_id), None)
    if row is None:
        raise ValueError("本人の共通価値観候補が見つかりません。")
    current = effective_corrections(store, user_id)
    contexts = {c.get("correction_id"): c for c in row.get("contexts", [])}
    if any(cid not in current or not allows_value_feedback(current[cid])
           or contexts.get(cid, {}).get("revision_id") != current[cid]["revision_id"]
           for cid in row.get("evidence_ids", [])):
        raise ValueError("根拠の訂正種類または内容が変更されています。現在版から共通候補を更新してください。")
    code = rating_code(rating)
    if code == "unrated":
        raise ValueError("評価を選択してください。")
    if code in ("modified", "rejected") and not correction.strip():
        raise ValueError("訂正・補足を入力してください。")
    status = {"supported": "confirmed", "modified": "confirmed_user_text", "rejected": "rejected", "uncertain": "uncertain"}[code]
    value_text = row["ai_value_text"] if code == "supported" else correction if code == "modified" else ""
    events = [e for e in store.rows("common_value_feedback", user_id) if e["common_value_id"] == common_value_id]
    latest = events[-1] if events else None
    if (latest and row.get("latest_feedback_id") == latest["common_feedback_id"]
            and latest["user_rating"] == rating and latest["user_correction"] == correction):
        return row
    event = dict(common_feedback_id=stable_id("cf", user_id, common_value_id, row.get("latest_feedback_id") or "initial", rating, correction),
        common_value_id=common_value_id, user_id=user_id, ai_hypothesis=row["ai_value_text"], user_rating=rating,
        user_correction=correction, value_text=value_text, confirmation_status=status, created_at=now_iso(), schema_version=SCHEMA_VERSION)
    store.put("common_value_feedback", event)
    row.update(value_text=value_text, confirmation_status=status, updated_at=now_iso(),
               latest_feedback_id=event["common_feedback_id"])
    store.put("common_values", row, mutable=True)
    return row


# 根拠と確認状態を付けて共通価値観プロファイルを取得する関数
def confirmed_common_values(user_id, store=None):
    store = store or ValueStore()
    events = store.rows("common_value_feedback", user_id)
    result = []
    current = effective_corrections(store, user_id)
    for row in store.rows("common_values", user_id):
        contexts = {c.get("correction_id"): c for c in row.get("contexts", [])}
        if any(cid not in current or not allows_value_feedback(current[cid])
               or contexts.get(cid, {}).get("revision_id") != current[cid]["revision_id"]
               for cid in row.get("evidence_ids", [])):
            continue
        related = [e for e in events if e["common_value_id"] == row["common_value_id"]]
        latest = related[-1] if related else None
        # 評価履歴の保存だけ成功した場合は古い確認状態を使わず、再試行まで除外する。
        if (latest and row.get("latest_feedback_id") == latest["common_feedback_id"]
                and row.get("confirmation_status") in USABLE_STATUSES
                and row.get("confirmation_status") == latest.get("confirmation_status")
                and int(row.get("evidence_count") or 0) >= 2):
            result.append(row)
    return result
