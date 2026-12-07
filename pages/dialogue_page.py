# -*- coding: utf-8 -*-
"""
分身AI同士の対話モード画面 (Dialogue Page)
- STEP 1: 対話相手の選択
- STEP 2: 話題の選択（ニュースまたは自由入力）
- STEP 3: 対話の進行（LINE風チャット・1クリック1発言）
- STEP 4: 本人による発言訂正機能と反映
"""
from performance_metrics import timed, user_action, mark_action_failed
from database import get_speech_style
from correction_jobs import deferred_enabled

import time
import textwrap
import streamlit as st
import uuid
from html import escape

from ui_common import inject_custom_css
from dialogue_data_interface import (
    get_available_partner_users,
    fetch_dialogue_persona,
    save_dialogue_session_result,
)
from dialogue_generator import (
    generate_dialogue_turn,
    analyze_dialogue_corrections,
)
from database import get_all_daily_news
from pages.correction_ui import render_type_selector
from correction_types import effective_message_text
from value_feedback import RATINGS, validate_value_feedback, preserve_feedback_inputs


# 対話モード画面を表示する関数
@timed('ui.dialogue_render')
# 処理内容を変更せず所要時間を計測する関数
def show_dialogue_page():
    """
    分身AI対話モードの画面制御。
    設定フェーズ（相手・話題選択）と対話フェーズ（チャットUI）を切り替える。
    """
    inject_custom_css()

    current_user_id = st.session_state.get("user_id")
    if not current_user_id:
        st.warning("ログイン情報が見つかりません。ログイン画面に戻ってください。")
        if st.button("ログイン画面へ"):
            st.session_state.app_mode = None
            st.rerun()
        return

    # セッション状態の初期化
    _init_dialogue_session_state()

    if (st.session_state.dlg_session_id
            and st.session_state.get("dlg_owner_id") != current_user_id):
        st.error("この対話は別のユーザーのデータです。元のユーザーでログインしてください。")
        if st.button("モード選択へ戻る（対話データを保持）"):
            st.session_state.app_mode = None
            st.rerun()
        return

    preserve_feedback_inputs(("dlg_difference_reason_", "dlg_tendency_", "dlg_user_added_"))

    # 画面上部バー（ナビゲーション）
    _render_navigation_bar()

    if st.session_state.dlg_status == "setup":
        _render_setup_screen(current_user_id)
    elif st.session_state.dlg_status == "chat":
        _render_chat_screen(current_user_id)
    elif st.session_state.dlg_status == "analysis":
        _render_analysis_screen()


# 対話モード用のセッション状態を初期化する関数
def _init_dialogue_session_state():
    if "dlg_status" not in st.session_state:
        st.session_state.dlg_status = "setup"  # "setup", "chat", "analysis"
    if "dlg_partner_id" not in st.session_state:
        st.session_state.dlg_partner_id = None
    if "dlg_partner_label" not in st.session_state:
        st.session_state.dlg_partner_label = None
    if "dlg_topic_data" not in st.session_state:
        st.session_state.dlg_topic_data = {"type": "free", "title": "", "text": "", "summary": ""}
    if "dlg_personas_cache" not in st.session_state:
        st.session_state.dlg_personas_cache = {}
    if "dlg_messages" not in st.session_state:
        st.session_state.dlg_messages = []
    if "dlg_session_corrections" not in st.session_state:
        st.session_state.dlg_session_corrections = []
    if "dlg_current_turn_user_id" not in st.session_state:
        st.session_state.dlg_current_turn_user_id = None
    if "dlg_is_generating" not in st.session_state:
        st.session_state.dlg_is_generating = False
    if "dlg_max_tokens" not in st.session_state:
        st.session_state.dlg_max_tokens = 1024
    if "dlg_editing_msg_id" not in st.session_state:
        st.session_state.dlg_editing_msg_id = None
    if "dlg_session_id" not in st.session_state:
        st.session_state.dlg_session_id = None
    if "dlg_analysis_result" not in st.session_state:
        st.session_state.dlg_analysis_result = None
    if "dlg_save_payload" not in st.session_state:
        st.session_state.dlg_save_payload = None
    if "dlg_exit_destination" not in st.session_state:
        st.session_state.dlg_exit_destination = "setup"

# 保存後の移動先を確定して対話状態をリセットする関数
def _complete_dialogue_exit():
    destination = st.session_state.get("dlg_exit_destination", "setup")
    _reset_dialogue_state()
    if destination == "mode":
        st.session_state.app_mode = None
    st.rerun()


# 本人の訂正を評価画面へ引き継いで終了を要求する関数
@timed('dialogue.end_request', action=True)
# 終了操作の画面遷移までの時間を計測する関数
def _request_dialogue_exit(destination):
    if st.session_state.get("dlg_editing_msg_id"):
        st.warning("編集中の発言を確定するか、キャンセルしてから終了してください。")
        return
    st.session_state.dlg_exit_destination = destination
    if st.session_state.dlg_status == "analysis" or any(
        c.get("msg_id") != "initial_opinion"
        for c in st.session_state.dlg_session_corrections
    ):
        st.session_state.dlg_status = "analysis"
        st.rerun()
    _complete_dialogue_exit()


# ナビゲーションバーを描画する関数
def _render_navigation_bar():
    nav_col1, nav_col2 = st.columns([1, 1])
    with nav_col1:
        if st.button("← モード選択に戻る", key="dlg_back_to_mode_select"):
            _request_dialogue_exit("mode")
    with nav_col2:
        if st.session_state.dlg_status in ("chat", "analysis"):
            if st.button("新しい対話を開始（話題・相手を再選択）", key="dlg_restart_btn"):
                _request_dialogue_exit("setup")


# 対話状態をリセットする関数
def _reset_dialogue_state():
    for key in list(st.session_state):
        if key.startswith(("dlg_difference_reason_", "dlg_tendency_", "dlg_user_added_", "dlg_correction_input_", "dlg_type_")):
            del st.session_state[key]
    st.session_state.dlg_analysis_result = None
    st.session_state.dlg_save_payload = None
    st.session_state.pop("dlg_save_error", None)
    st.session_state.dlg_exit_destination = "setup"
    st.session_state.dlg_owner_id = None
    st.session_state.dlg_status = "setup"
    st.session_state.dlg_messages = []
    st.session_state.dlg_session_corrections = []
    st.session_state.dlg_personas_cache = {}
    st.session_state.dlg_current_turn_user_id = None
    st.session_state.dlg_is_generating = False
    st.session_state.dlg_editing_msg_id = None
    st.session_state.dlg_session_id = None


# =============================================================================
# 1. 設定画面（対話相手・話題の選択）
# =============================================================================
# 対話相手とテーマの設定画面を描画する関数
def _render_setup_screen(current_user_id: str):
    header_html = (
        '<div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 14px; '
        'padding: 18px 22px; margin: 12px 0 24px 0; box-shadow: 0 2px 8px rgba(31, 41, 55, 0.04);">'
        '<h2 style="font-size: 20px; font-weight: 700; color: #1F2937; margin: 0 0 4px 0;">分身AI同士の対話</h2>'
        '<p style="font-size: 13.5px; color: #475569; margin: 0;">'
        '2人の参加者の分身AIが、蓄積された実際のデータに基づいて自律的に議論します。'
        '</p></div>'
    )
    st.markdown(header_html, unsafe_allow_html=True)

    # -------------------------------------------------------------------------
    # STEP 1: 対話相手の選択
    # -------------------------------------------------------------------------
    st.markdown("### STEP 1 ｜ 対話相手を選択")
    try:
        available_partners = get_available_partner_users(current_user_id=current_user_id, use_mock=False)
    except Exception as e:
        st.error(f'対話相手の一覧を取得できませんでした：詳細は管理者にお問い合わせください。')
        st.caption("登録ユーザーを取得できません。管理者にDBの接続状態を確認してください。")
        return

    if not available_partners:
        st.info("現在、対話相手として選択可能な他の登録ユーザーがいません。")
        return

    partner_options = {p["user_id"]: p["label"] for p in available_partners}
    selected_partner_id = st.selectbox(
        "対話する相手の分身AIを選択してください",
        options=list(partner_options.keys()),
        format_func=lambda uid: partner_options[uid],
        key="dlg_select_partner_box",
    )

    st.markdown("<hr style='margin: 24px 0;'>", unsafe_allow_html=True)

    # -------------------------------------------------------------------------
    # STEP 2: 話題の選択
    # -------------------------------------------------------------------------
    st.markdown("### STEP 2 ｜ 対話の話題を選択")

    # avatar_pageから引き継がれた話題があるか確認
    has_inherited_news = bool(
        st.session_state.dlg_topic_data.get("type") == "news"
        and st.session_state.dlg_topic_data.get("title")
    )

    topic_choice = st.radio(
        "話題の指定方法",
        options=["ニュースから選ぶ", "自由なテーマを入力する"],
        index=0 if has_inherited_news else 0,
        horizontal=True,
        key="dlg_topic_type_radio",
    )

    final_topic_data = {}

    if topic_choice == "ニュースから選ぶ":
        if has_inherited_news:
            inherited_title = st.session_state.dlg_topic_data.get("title")
            inherited_summary = st.session_state.dlg_topic_data.get("summary")
            st.info(f"📰 前の画面から引き継いだニュース:\n\n**「{inherited_title}」**")
            final_topic_data = {
                "type": "news",
                "title": inherited_title,
                "summary": inherited_summary,
                "text": f"ニュース「{inherited_title}」について",
            }
        else:
            try:
                all_news = get_all_daily_news()
                if all_news:
                    news_titles = [f"{n.get('title', '')} ({n.get('category', '')})" for n in all_news[:15]]
                    chosen_news_label = st.selectbox("議論するニュースを選択してください", options=news_titles)
                    chosen_index = news_titles.index(chosen_news_label)
                    chosen_news = all_news[chosen_index]
                    final_topic_data = {
                        "type": "news",
                        "title": chosen_news.get("title", ""),
                        "summary": chosen_news.get("ai_summary") or chosen_news.get("summary", ""),
                        "text": f"ニュース「{chosen_news.get('title')}」について",
                    }
                else:
                    st.warning("保存済みのニュースがありません。自由入力をご利用ください。")
            except Exception as e:
                st.error(f'ニュース一覧の取得に失敗しました: 詳細は管理者にお問い合わせください。')

    else:
        free_text = st.text_area(
            "2人の分身AIに議論させたいテーマや争点を自由に入力してください",
            height=100,
            placeholder="例：小学校での生成AI利用は原則推進すべきか、それとも禁止・制限すべきか。",
            key="dlg_free_topic_text",
        )
        if free_text.strip():
            final_topic_data = {
                "type": "free",
                "title": free_text.strip()[:30] + "...",
                "text": free_text.strip(),
                "summary": free_text.strip(),
            }

    # -------------------------------------------------------------------------
    # 詳細設定（LLM出力トークン数など・要件5）
    # -------------------------------------------------------------------------
    with st.expander("詳細設定（発言の長さ設定など）", expanded=False):
        # 以前の設定値が新しい範囲外の場合は補正
        st.session_state.dlg_max_tokens = max(
            512, min(2048, st.session_state.dlg_max_tokens)
        )

        max_tokens = st.slider(
            "1発言あたりの最大トークン数",
            min_value=512,
            max_value=2048,
            value=st.session_state.dlg_max_tokens,
            step=256,
            help="最大出力トークン数を設定します。通常は1024を推奨します。実際の発言は100〜150文字程度を目安に生成します。",
        )
        st.session_state.dlg_max_tokens = max_tokens

    st.markdown("<hr style='margin: 24px 0;'>", unsafe_allow_html=True)

    # -------------------------------------------------------------------------
    # STEP 3: 対話開始ボタン
    # -------------------------------------------------------------------------
    can_start = bool(selected_partner_id and final_topic_data.get("text"))

    if st.button("対話を開始する", type="primary", disabled=not can_start, use_container_width=True):
        # 対話ごとに一意のセッションIDを生成
        with user_action('dialogue.start'):
            st.session_state.dlg_session_id = f"dlg_{uuid.uuid4().hex}"
            st.session_state.dlg_owner_id = current_user_id
            st.session_state.dlg_analysis_result = None
            st.session_state.dlg_save_payload = None

            st.session_state.dlg_partner_id = selected_partner_id
            st.session_state.dlg_partner_label = partner_options[selected_partner_id]
            st.session_state.dlg_topic_data = final_topic_data

            with st.spinner("2人のプロフィールと過去の価値観・意見データを読み込んでいます..."):
                try:
                    # ログインユーザーのペルソナ取得（要件1：話題関連＋話題横断）
                    persona_a = fetch_dialogue_persona(
                        user_id=current_user_id,
                        topic_text=final_topic_data.get("text", ""),
                        use_mock=False,
                    )
                    # 相手ユーザーのペルソナ取得（要件1：話題関連＋話題横断）
                    persona_b = fetch_dialogue_persona(
                        user_id=selected_partner_id,
                        topic_text=final_topic_data.get("text", ""),
                        use_mock=False,
                    )

                    st.session_state.dlg_personas_cache = {
                        current_user_id: persona_a,
                        selected_partner_id: persona_b,
                    }
                    # 最初の発言者はログインユーザー（自分）
                    st.session_state.dlg_current_turn_user_id = current_user_id
                    st.session_state.dlg_status = "chat"
                    st.rerun()

                except Exception as e:
                    # 要件4: エラー発生時は自動モックに逃げず明示的にエラーを表示
                    mark_action_failed()
                    st.error(f'対話ペルソナの取得に失敗しました：詳細は管理者にお問い合わせください。')


# =============================================================================
# 2. チャット画面（LINE風チャットUI & 1発言ずつ進行）
# =============================================================================
# 対話の発言と操作画面を描画する関数
def _render_chat_screen(current_user_id: str):
    partner_id = st.session_state.dlg_partner_id
    partner_label = st.session_state.dlg_partner_label or partner_id
    topic_data = st.session_state.dlg_topic_data

    # 上部ヘッダー（話題の明示）
    topic_header_html = (
        '<div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 12px; '
        'padding: 12px 18px; margin-bottom: 18px; display: flex; justify-content: space-between; align-items: center;">'
        f'<div><span style="font-size: 12px; font-weight: 700; color: #4F46E5;">対話テーマ:</span> '
        f'<strong style="font-size: 14.5px; color: #1F2937;">{topic_data.get("text", "")}</strong></div>'
        f'<span style="font-size: 12.5px; color: #475569;">対話相手: {escape(partner_label)}</span>'
        '</div>'
    )
    st.markdown(topic_header_html, unsafe_allow_html=True)

    messages = st.session_state.dlg_messages

    # チャット吹き出し一覧の描画
    if not messages:
        st.info("対話の準備が完了しました。下の「最初の発言を生成する」ボタンを押してください。")
    else:
        for idx, msg in enumerate(messages):
            _render_message_bubble(msg, current_user_id, idx)

    # 編集中のメッセージがある場合の訂正フォーム
    if st.session_state.dlg_editing_msg_id is not None:
        _render_correction_input_box()

    st.markdown("<hr style='margin: 28px 0 18px 0;'>", unsafe_allow_html=True)

    # -------------------------------------------------------------------------
    # 操作系エリア（次の発言へ / 対話終了）
    # -------------------------------------------------------------------------
    btn_col1, btn_col2 = st.columns([2, 1])

    next_speaker_id = st.session_state.dlg_current_turn_user_id
    is_my_turn = (next_speaker_id == current_user_id)
    speaker_tag = "あなた" if is_my_turn else partner_id

    btn_label = f"次の発言へ（{speaker_tag}の番）" if messages else f"対話を開始する（{speaker_tag}の発言）"

    with btn_col1:
        generate_clicked = st.button(
            btn_label,
            type="primary",
            use_container_width=True,
            disabled=st.session_state.dlg_is_generating,
            key="dlg_generate_next_btn",
        )

    with btn_col2:
        if st.button("対話を終了する", use_container_width=True, key="dlg_finish_btn"):
            _request_dialogue_exit("setup")

    # 発言生成処理の実行
    if generate_clicked:
        with user_action('dialogue.continue' if messages else 'dialogue.first_turn'):
            st.session_state.dlg_is_generating = True
            with st.spinner(f"{speaker_tag}の分身AIが発言を考えています..."):
                try:
                    if st.session_state.get("dlg_persona_refresh_user") == next_speaker_id:
                        st.session_state.dlg_personas_cache[next_speaker_id] = fetch_dialogue_persona(
                            next_speaker_id, topic_text=topic_data.get("text", ""))
                        st.session_state.pop("dlg_persona_refresh_user", None)
                    speaker_persona = st.session_state.dlg_personas_cache.get(next_speaker_id, {})
                    turn_result = generate_dialogue_turn(
                        speaker_user_id=next_speaker_id,
                        speaker_persona=speaker_persona,
                        speech_style_id=get_speech_style(next_speaker_id)["preset_id"],
                        topic_data=topic_data,
                        messages=messages,
                        session_corrections=(
                            st.session_state.dlg_session_corrections
                            if is_my_turn
                            else []
                        ),
                        max_output_tokens=st.session_state.dlg_max_tokens,
                    )

                    new_msg = {
                        "msg_id": f"msg_{len(messages) + 1}",
                        "turn_index": len(messages) + 1,
                        "speaker_id": next_speaker_id,
                        "speaker_label": "あなた" if is_my_turn else partner_id,
                        "is_mine": is_my_turn,
                        "content": turn_result["content"],
                        "is_corrected": False,
                        "correction_text": "",
                        "llm_elapsed": turn_result["llm_elapsed"],
                        "total_elapsed": turn_result["total_elapsed"],
                        "created_at": time.strftime("%H:%M:%S"),
                    }
                    st.session_state.dlg_messages.append(new_msg)

                    # ターンを相手に交代
                    st.session_state.dlg_current_turn_user_id = (
                        partner_id if is_my_turn else current_user_id
                    )

                except Exception as e:
                    mark_action_failed()
                    st.error(f'発言の生成に失敗しました: 詳細は管理者にお問い合わせください。')

                finally:
                    st.session_state.dlg_is_generating = False
                    st.rerun()


# チャット吹き出しを描画する関数
def _render_message_bubble(msg: dict, current_user_id: str, index: int):
    is_mine = msg.get("is_mine", False)
    content = msg.get("content", "")
    is_corrected = msg.get("is_corrected", False)
    correction_text = msg.get("correction_text", "")
    speaker_label = msg.get("speaker_label", "発言者")
    llm_sec = msg.get("llm_elapsed", 0.0)
    total_sec = msg.get("total_elapsed", 0.0)

    # 吹き出しスタイル定義
    if is_mine:
        # 自分の分身AI（右寄せ・薄紫）
        container_style = (
            "margin-left: auto; margin-right: 0; max-width: 78%; "
            "background: #EEF2FF; border: 1px solid #C7D2FE; border-radius: 14px 14px 2px 14px; "
            "padding: 14px 18px; margin-bottom: 8px; box-shadow: 0 1px 4px rgba(79, 70, 229, 0.08);"
        )
        badge_style = "color: #3730A3; font-weight: 700; font-size: 13px;"
        text_color = "#1F2937"
    else:
        # 相手の分身AI（左寄せ・薄グレー）
        container_style = (
            "margin-left: 0; margin-right: auto; max-width: 78%; "
            "background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 14px 14px 14px 2px; "
            "padding: 14px 18px; margin-bottom: 8px; box-shadow: 0 1px 4px rgba(0, 0, 0, 0.04);"
        )
        badge_style = "color: #475569; font-weight: 700; font-size: 13px;"
        text_color = "#1F2937"

    # 訂正されたメッセージの表示調整（要件2：訂正後は訂正内容が正しい発言として表示される）
    display_content = effective_message_text(msg)

    corrected_badge = ""
    if is_corrected:
        corrected_badge = (
            '<span style="background: #FEF3C7; color: #92400E; border: 1px solid #FDE68A; '
            'font-size: 11px; font-weight: 600; padding: 1px 7px; border-radius: 4px; margin-left: 8px;">'
            '訂正済み</span>'
        )

    time_info = f'<span style="font-size: 11.5px; color: #94A3B8; margin-left: 10px;">生成: {total_sec}秒 (API: {llm_sec}秒)</span>'

    bubble_html = (
        f'<div style="{container_style}">'
        f'<div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">'
        f'<div><span style="{badge_style}">{speaker_label}</span>{corrected_badge}</div>'
        f'{time_info}'
        f'</div>'
        f'<div style="font-size: 14.5px; line-height: 1.6; color: {text_color}; white-space: pre-wrap;">{display_content}</div>'
        '</div>'
    )
    st.markdown(bubble_html, unsafe_allow_html=True)

    if is_corrected and msg.get("input_kind") == "instruction":
        st.caption(f"修正指示（発言文ではない）: {correction_text}")

    # 自分の発言に対する訂正ボタン（右寄せで配置）
    if is_mine:
        c_col1, c_col2 = st.columns([3, 1])
        with c_col2:
            edit_btn_label = "この発言を再訂正" if is_corrected else "この発言を訂正する"
            if st.button(edit_btn_label, key=f"edit_btn_{msg['msg_id']}", use_container_width=True):
                st.session_state.dlg_editing_msg_id = msg["msg_id"]
                st.rerun()


# 発言訂正の入力ボックスを描画する関数
def _render_correction_input_box():
    target_msg_id = st.session_state.dlg_editing_msg_id
    messages = st.session_state.dlg_messages
    target_msg = next((m for m in messages if m["msg_id"] == target_msg_id), None)

    if not target_msg or target_msg.get("speaker_id") != st.session_state.user_id:
        st.session_state.dlg_editing_msg_id = None
        return

    with st.container(border=True):
        st.markdown(f"**発言の訂正**（対象: `{target_msg['speaker_label']}` の発言）")
        st.caption(f"元の発言: 「{target_msg['content']}」")

        selection = render_type_selector(
            f"dlg_type_{st.session_state.dlg_session_id}_{target_msg_id}",
            default=target_msg.get("final_type"), selected_type=target_msg.get("selected_type"), input_default=target_msg.get("input_kind"))
        current_val = target_msg.get("correction_text") or (target_msg.get("content", "") if selection["input_kind"] == "replacement" else "")
        buffer_key = f"dlg_correction_input_{st.session_state.dlg_session_id}_{target_msg_id}"
        if (selection["input_kind"] == "instruction" and not target_msg.get("is_corrected")
                and st.session_state.get(buffer_key) == target_msg.get("content", "")):
            st.session_state[buffer_key] = ""
        new_correction = st.text_area(
            "あなたなら何と言いますか？（または分身AIへの訂正指示を入力してください）",
            value=current_val,
            height=90, disabled=selection["final_type"] == "unknown",
            key=f"dlg_correction_input_{st.session_state.dlg_session_id}_{target_msg_id}",
            help="例：効率化よりも子どもの自律的な思考を優先するスタンスで話してください。",
        )

        col_save, col_cancel = st.columns([1, 1])
        with col_save:
            if st.button("訂正を確定する", type="primary", use_container_width=True):
                with user_action('dialogue.correct'):
                    if selection["final_type"] == "unknown":
                        st.warning("訂正種類を選択してください。")
                        return
                    if new_correction.strip():
                        st.session_state.dlg_analysis_result = None
                        target_msg.update(selection)
                        target_msg["is_corrected"] = True
                        target_msg["correction_text"] = new_correction.strip()

                        # セッション訂正リストに追加（要件3：古い訂正も全て保持）
                        st.session_state.dlg_session_corrections.append({
                            "msg_id": target_msg_id,
                            "original_snippet": target_msg["content"][:40],
                            "correction_text": new_correction.strip(),
                            "timestamp": time.time(), **selection,
                        })
                        st.success("訂正内容を保存しました。次の発言から反映されます。")

                    st.session_state.dlg_editing_msg_id = None
                    st.rerun()

        with col_cancel:
            if st.button("キャンセル", use_container_width=True):
                st.session_state.dlg_editing_msg_id = None
                st.rerun()

# 対話終了後の価値観分析と本人による評価を表示して保存する関数
def _render_analysis_screen():
    st.subheader("対話の訂正内容と価値観の分析")
    st.caption("訂正と本人評価を先にPostgreSQLへ保存し、検索への反映は後続処理で行います。"
               if deferred_enabled() else "GoogleスプレッドシートとPineconeへの保存が完了してから、選択した画面へ移動します。")
    if st.session_state.dlg_analysis_result is None:
        with user_action('dialogue.end_analysis'):
            with st.spinner("訂正内容から価値観・判断傾向を分析しています..."):
                try:
                    st.session_state.dlg_analysis_result = analyze_dialogue_corrections(
                        topic_data=st.session_state.dlg_topic_data,
                        messages=st.session_state.dlg_messages,
                        corrections=st.session_state.dlg_session_corrections,
                        max_items=2,
                        current_user_id=st.session_state.user_id,
                    )
                except Exception as e:
                    mark_action_failed()
                    st.error(f'価値観分析に失敗しました: 詳細は管理者にお問い合わせください。')
                    if st.button("分析を再試行"):
                        st.rerun()
                    return

    if st.session_state.get("dlg_save_error"):
        st.error(st.session_state.dlg_save_error)
    results = st.session_state.dlg_analysis_result
    locked = st.session_state.get("dlg_save_payload") is not None
    if locked:
        st.info("保存を再試行できます。途中保存との整合性を保つため、確定した入力内容を保持しています。")
    if not results:
        st.info("価値観の分析対象はありません。具体的な訂正履歴を保存して終了できます。")
    st.write(f"分析対象：{len(results)}件")
    feedback = []
    for index, item in enumerate(results):
        suffix = f"{st.session_state.dlg_session_id}_{item['msg_id']}"
        st.divider()
        st.subheader(f"訂正 {index + 1}")
        st.write("**AIの元の発言**")
        st.write(item["original_text"])
        st.write("**本人が訂正した発言**")
        st.write(item["corrected_text"])
        st.write("**予測がずれた理由についてのAIの推測**")
        reason = st.text_area(
            "予測がずれた理由", value=item["difference_reason"], height=150,
            key=f"dlg_difference_reason_{suffix}", disabled=locked,
        )
        st.write("**価値観・判断傾向の確認**")
        feedback_items = []
        for tendency_index, tendency in enumerate(item["inferred_tendencies"], start=1):
            st.write(f"**仮説{tendency_index}：{tendency}**")
            rating = st.radio(
                "この推測はあなたに当てはまりますか？", options=RATINGS,
                index=None, key=f"dlg_tendency_rating_{suffix}_{tendency_index}", disabled=locked,
            )
            correction = ""
            if rating in ("一部合っている", "違う"):
                correction = st.text_area(
                    "どこが違うか、あなたの考えを教えてください", height=100,
                    key=f"dlg_tendency_correction_{suffix}_{tendency_index}", disabled=locked,
                )
            feedback_items.append({
                "hypothesis_index": tendency_index, "ai_hypothesis": tendency,
                "user_rating": rating, "user_correction": correction.strip(),
            })
        st.markdown("**その他の価値観・判断傾向**")
        st.caption("AIが提示した仮説以外に、今回の回答や訂正を通じて気づいた、ご自身の価値観・判断傾向はありますか？")
        added = st.text_area(
            "ご自身の価値観・判断傾向（任意）", height=100,
            key=f"dlg_user_added_{suffix}", disabled=locked,
        )
        feedback.append({
            "msg_id": item["msg_id"], "original_text": item["original_text"],
            "corrected_text": item["corrected_text"],
            "ai_difference_reason": item["difference_reason"],
            "user_final_difference_reason": reason.strip(),
            "feedback_items": feedback_items, "user_added": added.strip(),
        })

    if st.button("評価結果を保存して終了する", type="primary", use_container_width=True):
        with user_action('dialogue.end_save'):
            try:
                if st.session_state.get("dlg_owner_id") != st.session_state.user_id:
                    raise ValueError("ログイン本人と対話の所有者が一致しません。")
                for item in (st.session_state.dlg_save_payload if locked else feedback):
                    validate_value_feedback(item["feedback_items"])

            except ValueError as e:
                mark_action_failed()
                st.warning(str(e))
                return
            if not locked:
                # 一部の書き込みだけ成功しても、同じ確定内容と固定IDで再試行する。
                st.session_state.dlg_save_payload = feedback
            try:
                saved = save_dialogue_session_result(
                    session_id=st.session_state.dlg_session_id,
                    user_a_id=st.session_state.user_id,
                    user_b_id=st.session_state.dlg_partner_id,
                    topic_data=st.session_state.dlg_topic_data,
                    messages=st.session_state.dlg_messages,
                    corrections=st.session_state.dlg_session_corrections,
                    analysis_feedback=st.session_state.dlg_save_payload,
                )
                if not saved:
                    raise RuntimeError("保存の完了を確認できませんでした。")
                from experiment_usage import record_completed_usage
                record_completed_usage(st.session_state.user_id, 'dialogue_session', st.session_state.dlg_session_id)
            except Exception as e:
                mark_action_failed()
                st.session_state.dlg_save_error = f'評価結果の保存に失敗しました: 詳細は管理者にお問い合わせください。'
                mark_action_failed()
                st.error(st.session_state.dlg_save_error)
                st.warning("入力内容と対話データは保持されています。保存ボタンで再試行してください。")
                if not locked:
                    st.rerun()
                return
            # 再実行をまたいで移動先の画面に保存完了を表示する。
            st.session_state.save_completion_notice = {
                "user_id": st.session_state.user_id,
                "message": ("訂正と評価をPostgreSQLへ保存しました。検索への反映は処理待ちです。"
                            if deferred_enabled() else "保存を終了しました。"),
            }
            if any(c.get("final_type") == "value" for c in st.session_state.dlg_session_corrections):
                st.session_state.value_review_completed_key = st.session_state.dlg_session_id
            _complete_dialogue_exit()
