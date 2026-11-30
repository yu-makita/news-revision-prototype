# -*- coding: utf-8 -*-
"""
分身AI対話モード データ連携インターフェースモジュール。
PostgreSQL および Pinecone との接続・データ取得・保存の境界層を提供する。

【設計方針】
- PostgreSQLのサーバー側接続設定を使い、Google Sheetsへフォールバックしない。
- モックモード（use_mock=True）は明示的に指定した場合のみ動作し、通常時はエラーをそのまま報告する。
- 対話開始時に、話題特化の記憶と話題横断の一般的価値観・判断傾向の両方を取得可能にする。
"""
from performance_metrics import timed
from access_control import shared_persona_read, in_web_session, shared_partner_ids
from correction_jobs import atomic_deferred_save

import time
import streamlit as st
from database import get_user, get_spreadsheet, save_value_feedback
from pinecone_client import search_memories, save_memory
from value_feedback import build_value_feedback_records, save_value_feedback_records
from value_rag import fetch_value_rag
from value_learning import schema_enabled, persist_learning
from value_models import correction_record
from correction_types import correction_type, input_kind, effective_message_text, latest_session_corrections


# 対話相手として選択可能なユーザー一覧を取得する関数
def get_available_partner_users(
    current_user_id: str,
    use_mock: bool = False,
) -> list[dict]:
    """
    登録済みユーザーの一覧を取得し、ログイン中の自分自身を除外した対話候補リストを返す。

    Args:
        current_user_id: ログイン中のユーザーID（除外対象）
        use_mock: Trueの場合のみテスト用ダミーデータを返す。通常時はFalse。

    Returns:
        list[dict]: [{"user_id": "P0002", "label": "P0002 (30代 / エンジニア)"}, ...]

    Raises:
        Exception: 通常モードでデータ取得に失敗した場合は自動切り替えせず例外を発生させる。
    """
    if use_mock:
        # 明示的に指定された場合のみモックデータを返す
        dummy_users = [
            {"user_id": "P0002", "label": "P0002 (30代 / エンジニア / 東京都)"},
            {"user_id": "P0003", "label": "P0003 (20代 / 大学院生 / 大阪府)"},
            {"user_id": "P0004", "label": "P0004 (40代 / 会社役員 / 愛知県)"},
        ]
        return [u for u in dummy_users if u["user_id"] != current_user_id]

    if in_web_session():
        return [{"user_id": uid, "label": f"対話相手 {uid}"} for uid in shared_partner_ids(current_user_id)]

    try:
        spreadsheet = get_spreadsheet()
        sheet = spreadsheet.worksheet("users")
        records = sheet.get_all_records()

        partner_list = []
        for r in records:
            uid = str(r.get("user_id", "")).strip().upper()
            if not uid or uid == current_user_id.strip().upper():
                continue

            age = r.get("age", "年代不明")
            occ = r.get("occupation", "職業不明")
            pref = r.get("prefecture", "")
            label = f"{uid} ({age} / {occ}" + (f" / {pref})" if pref else ")")

            partner_list.append({
                "user_id": uid,
                "label": label,
                "profile": r,
            })

        return partner_list

    except Exception as e:
        # モックへ自動切り替えせず、呼び出し元にエラーを明示的に通知する
        raise RuntimeError("PostgreSQLからのユーザー一覧取得に失敗しました。") from None


# 対話開始時に対象ユーザーのペルソナ情報を取得する関数
@timed('dialogue.persona')
@shared_persona_read
# 処理内容を変更せず所要時間を計測する関数
def fetch_dialogue_persona(
    user_id: str,
    topic_text: str = "",
    use_mock: bool = False,
    topic_top_k: int = 5,
    general_top_k: int = 5,
    memory_types: list[str] | None = None,
) -> dict:
    """
    指定ユーザーの基本情報、Big Five、およびPineconeからの過去の記憶（話題関連＋話題横断）を取得する。
    対話開始時に1回だけ呼び出し、対話中はキャッシュして再利用する。

    Args:
        user_id: 対象ユーザーID
        topic_text: 今回の対話テーマ（話題特化検索クエリ用）
        use_mock: Trueの場合のみテスト用モックペルソナを返す。
        topic_top_k: 話題に関連する意見・訂正履歴の取得件数（設定可能）
        general_top_k: 話題を横断する一般的な価値観・判断傾向の取得件数（設定可能）
        memory_types: 取得する記憶の種類リスト（省略時は ["correction", "value_feedback"]）

    Returns:
        dict: {
            "user_id": str,
            "profile": dict,             # 基本情報 + Big Five
            "topic_memories": list[str], # 話題に関連する意見・訂正履歴
            "general_values": list[str], # 話題横断的な価値観・判断傾向
            "fetched_at": float,
        }

    Raises:
        Exception: 通常モードでデータ取得に失敗した場合は例外を発生させる。
    """
    if memory_types is None:
        memory_types = ["correction", "dialogue_correction", "value_feedback"]

    # モックモードが明示的に指定された場合
    if use_mock:
        return {
            "user_id": user_id,
            "profile": {
                "age": "30代",
                "occupation": "研究員",
                "prefecture": "東京都",
                "interests": ["科学技術", "教育", "環境"],
                "big5": {
                    "extraversion": 3,
                    "agreeableness": 4,
                    "conscientiousness": 5,
                    "emotionality": 2,
                    "creativity": 4,
                },
            },
            "topic_memories": [
                "【過去の意見】技術導入は推進すべきだが、利用者の主体的な判断力を奪わない設計が必須である。",
            ],
            "general_values": [
                "【価値観・判断傾向】短期間の効率性よりも、長期的・持続的な教育効果や人間の自律性を最重視する。",
            ],
            "fetched_at": time.time(),
        }

    # =========================================================================
    # 本番データ取得処理（Google Sheets & Pinecone）
    # =========================================================================
    # 1. Google Sheetsからユーザープロフィールを取得
    try:
        user_profile = get_user(user_id)
        if user_profile is None:
            raise ValueError(f"ユーザーID '{user_id}' の登録情報が見つかりません。")
    except Exception as e:
        raise RuntimeError(f"ユーザープロフィールの取得に失敗しました ({user_id}): {e}") from e

    try:
        memories = fetch_value_rag(user_id, topic_text, top_k=topic_top_k)
    except Exception as e:
        raise RuntimeError(f"Pinecone・価値観原本からの記憶取得に失敗しました ({user_id}): {e}") from e
    return {"user_id": user_id, "profile": user_profile, **memories, "fetched_at": time.time()}


# Pineconeの検索結果からhitリストを取得する関数
def _extract_hits(search_results) -> list[dict]:
    if search_results is None:
        return []
    if hasattr(search_results, "to_dict"):
        search_data = search_results.to_dict()
    elif isinstance(search_results, dict):
        search_data = search_results
    else:
        search_data = dict(search_results)

    return search_data.get("result", {}).get("hits", [])


# 対話の訂正と価値観評価を各保存先に保存する関数
@timed('dialogue.save_corrections')
@timed('correction.mandatory_save')
@atomic_deferred_save
# 処理内容を変更せず所要時間を計測する関数
def save_dialogue_session_result(
    session_id: str,
    user_a_id: str,
    user_b_id: str,
    topic_data: dict,
    messages: list[dict],
    corrections: list[dict],
    analysis_feedback: list[dict] | None = None,
) -> bool:
    """
    対話中にログインユーザー（user_a_id）が行った訂正を
    dialogue_correctionとしてPineconeに保存する。
    価値観の評価はニュースと同じvalue_feedbackシートにも保存する。

    同じ発言に複数回訂正があった場合は、最後の訂正を保存する。
    同じセッションを再保存しても重複しないよう固定IDを使用する。
    """

    if not user_a_id or not session_id:
        raise ValueError("保存先ユーザーまたは対話セッションIDがありません。")

    if any(correction_type(c) != "unknown" for c in corrections) and not schema_enabled():
        raise ValueError("訂正種類の保存には、シートの末尾拡張後にVALUE_SCHEMA_V2_ENABLEDを有効にしてください。")

    if any(correction_type(c) == "value" for c in latest_session_corrections(corrections)) and analysis_feedback is None:
        raise ValueError("訂正の分析・評価を完了してから保存してください。")

    # 訂正がない場合は保存せず終了
    if not corrections:
        print("[Dialogue] 訂正がないため、Pineconeへの保存をスキップしました。")
        return True

    # 発言IDから発言データを取得できるようにする
    message_map = {
        msg["msg_id"]: msg
        for msg in messages
        if msg.get("msg_id")
    }

    # 同じ発言への複数の訂正は最後のものを採用する
    latest_corrections = {}

    for correction in corrections:
        msg_id = correction.get("msg_id")

        if msg_id == "initial_opinion":
            # ニュースから引き継いだ前提は対話中の訂正ではない。
            continue
        if msg_id:
            latest_corrections[msg_id] = correction

    # 話題情報を文字列に変換
    topic_type = topic_data.get("type", "free")

    if topic_type == "news":
        topic_text = (
            f"{topic_data.get('title', '')}\n"
            f"{topic_data.get('summary', '')}"
        ).strip()
    else:
        topic_text = str(topic_data.get("text", "")).strip()

    # 書き込み前にすべての評価と対象発言を検証する。
    value_records = []
    reason_map = {}
    seen_analysis_ids = set()
    if analysis_feedback is not None and len(analysis_feedback) > 2:
        raise ValueError("分析対象は最大2件です。")
    for item in analysis_feedback or []:
        msg_id = item["msg_id"]
        target = message_map.get(msg_id)
        if (msg_id in seen_analysis_ids or msg_id not in latest_corrections
                or target is None or target.get("speaker_id") != user_a_id):
            raise ValueError("本人の訂正以外の評価は保存できません。")
        if correction_type(latest_corrections[msg_id]) != "value":
            raise ValueError("価値観以外の訂正は価値観評価へ保存できません。")
        seen_analysis_ids.add(msg_id)
        if (item["original_text"] != str(target.get("content", "")).strip()
                or item["corrected_text"] != str(latest_corrections[msg_id].get("correction_text", "")).strip()):
            raise ValueError("評価対象が最新の訂正と一致しません。")
        if len(item["feedback_items"]) > 2:
            raise ValueError("価値観の仮説は最大2件です。")
        if (not isinstance(item["ai_difference_reason"], str)
                or not item["ai_difference_reason"].strip()
                or not isinstance(item["user_final_difference_reason"], str)):
            raise ValueError("予測がずれた理由を確認・入力してください。")
        reason_map[msg_id] = {
            "ai_difference_reason": item["ai_difference_reason"],
            "user_final_difference_reason": item["user_final_difference_reason"],
        }
        value_records.extend(build_value_feedback_records(
            correction_id=f"dialogue_{session_id}_{msg_id}",
            session_id=session_id, source="dialogue", context_title=topic_text,
            feedback_items=item["feedback_items"], user_added=item["user_added"],
            ai_difference_reason=item["ai_difference_reason"],
            user_final_difference_reason=item["user_final_difference_reason"],
            extra_metadata={"msg_id": str(msg_id), "topic": topic_text,
                            "original_text": item["original_text"],
                            "corrected_text": item["corrected_text"],
                            "topic_type": str(topic_type), "partner_id": str(user_b_id)},
        ))

    for msg_id in latest_corrections:
        if msg_id not in message_map or message_map[msg_id].get("speaker_id") != user_a_id:
            raise ValueError(f"本人の訂正以外は保存できません: {msg_id}")

    if not analysis_feedback and any(
        correction_type(correction) == "value"
        and str(message_map[msg_id].get("content", "")).strip()
        and str(correction.get("correction_text", "")).strip()
        and str(message_map[msg_id].get("content", "")).strip()
        != str(correction.get("correction_text", "")).strip()
        for msg_id, correction in latest_corrections.items()
    ):
        raise ValueError("本人の訂正について分析・評価が必要です。")

    # ニュースと同じ8列・固定IDの保存関数で、全4択の評価履歴を残す。
    # 「判断できない」はシートには残し、Pineconeの価値観記憶からは除外する。
    for item in analysis_feedback or []:
        sheet_feedback = list(item["feedback_items"])
        if item["user_added"].strip():
            # 仮説番号0・仮説と評価は空欄とし、本人の自由記述を訂正・補足列に残す。
            sheet_feedback.append({
                "hypothesis_index": 0,
                "ai_hypothesis": "",
                "user_rating": "",
                "user_correction": item["user_added"].strip(),
            })
        if sheet_feedback:
            try:
                save_value_feedback(
                    correction_id=f"dialogue_{session_id}_{item['msg_id']}",
                    user_id=user_a_id,
                    feedback_items=sheet_feedback,
                )
            except Exception as e:
                raise RuntimeError(
                    f"Googleスプレッドシートへの価値観評価の保存に失敗しました: {e}"
                ) from e

    saved_count = 0

    # 訂正された発言を1件ずつ保存
    for msg_id, correction in latest_corrections.items():

        target_msg = message_map.get(msg_id)

        if target_msg is None:
            raise ValueError(
                f"訂正対象の発言が見つかりません: {msg_id}"
            )

        # 本人の発言だけを学習対象にする
        if target_msg.get("speaker_id") != user_a_id:
            raise ValueError(
                f"本人以外の発言は保存できません: {msg_id}"
            )

        original_text = str(target_msg.get("content", "")).strip()

        corrected_text = str(
            correction.get("correction_text", "")
        ).strip()

        if not corrected_text:
            continue

        # 訂正対象の直前の発言を取得
        previous_message = ""

        for i, msg in enumerate(messages):
            if msg.get("msg_id") == msg_id:
                if i > 0:
                    prev = messages[i - 1]

                    # 直前の発言が訂正済みなら訂正後の文章を使う
                    prev_content = effective_message_text(prev)

                    previous_message = (
                        f"{prev.get('speaker_id', '不明')}: "
                        f"{prev_content}"
                    )
                break

        # Pineconeの検索対象となる文章
        memory_text = (
            f"【対話テーマ】{topic_text}\n"
            f"【直前の発言】{previous_message}\n"
            f"【AIが生成した元の発言】{original_text}\n"
            f"【本人が訂正した発言】{corrected_text}"
        )

        # 同一セッション・同一発言は同じIDで保存
        memory_id = f"dialogue_{session_id}_{msg_id}"

        metadata = {
            "session_id": str(session_id),
            "msg_id": str(msg_id),
            "topic_type": str(topic_type),
            "topic": topic_text,
            "original_text": original_text,
            "corrected_text": corrected_text,
            "partner_id": str(user_b_id),
            "selected_type": correction.get("selected_type") or "unknown",
            "final_type": correction_type(correction), "input_kind": input_kind(correction),
        }

        metadata.update(reason_map.get(msg_id, {}))

        if schema_enabled():
            evidence = correction_record(
                user_id=user_a_id, correction_id=memory_id, source_type="dialogue", session_id=session_id,
                msg_id=msg_id, context_title=topic_data.get("title") or topic_text,
                context_text=topic_text + "\n直前の発言: " + previous_message,
                original_ai_text=original_text, user_corrected_text=corrected_text,
                user_reason=(reason_map.get(msg_id, {}).get("user_final_difference_reason", "")
                    if reason_map.get(msg_id, {}).get("user_final_difference_reason", "")
                    != reason_map.get(msg_id, {}).get("ai_difference_reason", "") else ""),
                has_user_correction=True, previous_message=previous_message, partner_id=user_b_id,
                selected_type=correction.get("selected_type") or "unknown",
                final_type=correction_type(correction), input_kind=input_kind(correction),
                **reason_map.get(msg_id, {}))
            analysis = next((a for a in analysis_feedback or [] if a["msg_id"] == msg_id), {})
            persist_learning(evidence, analysis.get("feedback_items", []), analysis.get("user_added", ""))
            saved_count += 1
            continue

        # ログイン本人のNamespaceにのみ保存
        save_memory(
            memory_id=memory_id,
            user_id=user_a_id,
            memory_type="dialogue_correction",
            text=memory_text,
            metadata=metadata,
        )

        saved_count += 1

    if not schema_enabled():
        save_value_feedback_records(user_a_id, value_records)

    print(
        f"[Dialogue] {saved_count}件の対話訂正を保存しました。"
    )

    return True
