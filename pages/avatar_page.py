from participant_ui import is_user_mode, render_opinion_editor, render_reason_input, render_rating, render_opinion_selector, render_compact_text
# -*- coding: utf-8 -*-
"""
分身AIの意見予測・訂正画面 (Avatar Page)
- 画面①: 選択したニュースについての中心的な争点・意見候補の確認、および本人の意見選択
- 画面②: AIの予測と本人の回答の比較、意見の確定・修正、判断傾向の評価と保存
"""
from performance_metrics import timed, user_action, mark_action_failed

import textwrap
import time
import streamlit as st

from opinion_generator import (
    generate_opinion_candidates,
    predict_user_opinion,
)
from database import save_correction, save_value_feedback, get_speech_style
from pinecone_client import save_memory
from review_generator import generate_review
from value_learning import schema_enabled, persist_news_learning
from value_feedback import build_value_feedback_records, save_value_feedback_records, preserve_feedback_inputs, validate_value_feedback

from ui_common import (
    inject_custom_css,
    render_common_header,
    get_category_badge_html,
)


# 分身AI画面を表示する関数
@timed('ui.news_render')
# 処理内容を変更せず所要時間を計測する関数
def show_avatar_page():
    current_user_id = st.session_state.get("user_id")
    if not current_user_id:
        st.error("ログイン情報がありません。")
        return
    pending_save = st.session_state.get("news_save_payload")
    if pending_save and pending_save["user_id"] != current_user_id:
        st.error("別のユーザーの未保存データがあります。元のユーザーでログインしてください。")
        if st.button("モード選択へ戻る（入力内容を保持）"):
            st.session_state.app_mode = None
            st.rerun()
        return
    previous_owner = st.session_state.get("avatar_feedback_owner")
    if previous_owner and previous_owner != current_user_id:
        for key in list(st.session_state):
            if key.startswith(("review_", "tendency_", "user_custom_value_", "participant_edit_", "participant_reason_", "opinion_selection_", "opinion_correction_")) or key in (
                "opinion_prediction", "opinion_candidates", "opinion_response", "pending_opinion_response",
            ):
                st.session_state.pop(key, None)
    st.session_state.avatar_feedback_owner = current_user_id
    preserve_feedback_inputs(("review_", "tendency_", "user_custom_value_", "participant_edit_", "participant_reason_", "opinion_selection_", "opinion_correction_"))
    save_locked = st.session_state.get("news_save_payload") is not None
    feedback_locked = save_locked or bool((st.session_state.get("opinion_response") or {}).get("feedback_saved"))
    if save_locked:
        st.info("確定した入力内容を保持しています。保存を再試行してください。")
    if st.session_state.get("news_save_error"):
        st.error(st.session_state.news_save_error)
    # 共通CSSを適用
    inject_custom_css()

    # ==========================================
    # 上部ナビゲーションバー
    # ==========================================
    nav_col1, nav_col2 = st.columns([1, 1])

    with nav_col1:
        if st.button("← ニュース選択に戻る", key="back_to_news_list", disabled=save_locked):
            st.session_state.avatar_mode = False
            st.session_state.pop("opinion_candidates", None)
            st.session_state.pop("opinion_prediction", None)
            st.session_state.pop("opinion_response", None)
            st.session_state.pop("review_mode", None)
            st.session_state.pop("review_result", None)
            st.rerun()

    with nav_col2:
        if st.button("← ログイン画面に戻る", key="back_to_login_from_avatar", disabled=save_locked):
            st.session_state.user_id = None
            st.session_state.register_mode = False
            st.session_state.edit_profile = False
            st.session_state.avatar_mode = False
            st.session_state.recommendation_result = None
            st.session_state.selected_news = None
            st.session_state.article_summary = None
            st.session_state.summary_news_id = None
            st.session_state.opinion_candidates = None
            st.session_state.opinion_prediction = None
            st.session_state.pop("opinion_response", None)
            st.session_state.pop("review_mode", None)
            st.session_state.pop("review_result", None)
            st.rerun()

    # ==========================================
    # 選択したニュースを取得
    # ==========================================
    selected_news = st.session_state.get("selected_news")

    if selected_news is None:
        st.error("選択したニュースを取得できませんでした。")
        return

    news_id = selected_news.get("news_id")

    # 別の記事を選んだ場合は前回の情報をリセット
    if st.session_state.get("summary_news_id") != news_id:
        st.session_state.article_summary = None
        st.session_state.summary_news_id = news_id
        st.session_state.opinion_candidates = None
        st.session_state.opinion_prediction = None
        st.session_state.review_mode = False
        st.session_state.review_result = None
        st.session_state.pop("opinion_response", None)

    # ニュース一覧ページと同じ要約を保持
    article_summary = (
        selected_news.get("ai_summary")
        or selected_news.get("summary")
        or "要約を取得できませんでした。"
    )
    st.session_state.article_summary = article_summary

    in_review_mode = st.session_state.get("review_mode", False)

    # ==========================================
    # 共通ヘッダー（進捗ステップ表示）
    # ==========================================
    if in_review_mode:
        render_common_header(
            title="あなたの考えの確認・訂正",
            subtitle="あなたの意見と考え方を確認します。" if is_user_mode() else "AIの予測とあなたの回答を比較し、意見の下書きや判断傾向の推測を確認・訂正します。",
            current_step=3,
        )
    else:
        render_common_header(
            title="分身AIの意見分析",
            subtitle="あなたの考えに近い意見を1つ選んでください。" if is_user_mode() else "記事の中心的な争点と意見候補を確認し、あなたの考えに最も近いものを選んでください。",
            current_step=2,
        )

    # ==========================================
    # 4-1. 選択ニュースのコンパクト表示カード
    # ==========================================
    news_title = selected_news.get("title", "タイトルなし")
    news_url = selected_news.get("url", "#")
    news_cat = selected_news.get("category", "")
    news_source = selected_news.get("source") or ""

    news_card_html = textwrap.dedent(
        f"""
        <div style="
            background: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 14px;
            padding: 18px 20px;
            margin-bottom: 24px;
            box-shadow: 0 2px 8px rgba(31, 41, 55, 0.03);
        ">
            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; flex-wrap: wrap; gap: 8px;">
                <div style="display: flex; align-items: center; gap: 8px;">
                    <span style="font-size: 12px; font-weight: 700; color: #4F46E5;">選択中のニュース</span>
                    {get_category_badge_html(news_cat)}
                </div>
                <span style="font-size: 12.5px; color: #475569;">配信元：{news_source}</span>
            </div>
            <div style="font-size: 17px; font-weight: 700; line-height: 1.45; margin-bottom: 10px;">
                <a href="{news_url}" target="_blank" style="color: #1F2937; text-decoration: none;">
                    「{news_title}」
                </a>
            </div>
            <div style="
                background: #F8FAFC;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 10px 14px;
                font-size: 13.5px;
                color: #374151;
                line-height: 1.6;
            ">
                <strong style="color: #1F2937;">記事の要約：</strong>{article_summary}
            </div>
        </div>
        """
    ).strip()
    if is_user_mode():
        st.caption(news_cat)
        st.write("**" + news_title + "**")
        with st.expander("記事の概要"):
            st.write(article_summary)
    else:
        st.markdown(news_card_html, unsafe_allow_html=True)

    # =========================================================================
    # 画面②：本人の意見とAIの予測を確認・訂正 (review_mode == True)
    # =========================================================================
    if in_review_mode:
        review_result = st.session_state.get("review_result")
        pending_response = st.session_state.get("pending_opinion_response")
        prediction = st.session_state.get("opinion_prediction")
        opinion_candidates = st.session_state.get("opinion_candidates")

        if not review_result or not pending_response or not prediction:
            st.error("確認画面に必要な情報を取得できませんでした。")
            return

        # ---------------------------------------------------------------------
        # 4-3. STEP 1｜AIの予測を確認（比較カード ＆ 一致判定）
        # ---------------------------------------------------------------------
        step1_title_html = textwrap.dedent(
            """
            <div style="margin: 28px 0 16px 0;">
                <h2 style="font-size: 20px; font-weight: 700; color: #1F2937; margin: 0 0 4px 0;">
                    STEP 1 ｜ AIの予測を確認
                </h2>
                <p style="font-size: 13.5px; color: #475569; margin: 0;">
                    分身AIが事前に予測した意見と、あなたが実際に選択した回答を比較します。
                </p>
            </div>
            """
        ).strip()
        if is_user_mode():
            st.subheader("1. 予測とあなたの回答")
        else:
            st.markdown(step1_title_html, unsafe_allow_html=True)

        ai_predicted_index = str(prediction.get("predicted_opinion_id", ""))
        user_selected_index = str(pending_response.get("selected_opinion_id", ""))
        is_matched = (
            ai_predicted_index == user_selected_index
            and user_selected_index != "none"
        )

        # 一致・不一致バッジの表示
        if is_matched:
            matched_badge_html = textwrap.dedent(
                """
                <div style="
                    display: inline-flex;
                    align-items: center;
                    gap: 8px;
                    background: #ECFDF5;
                    border: 1px solid #A7F3D0;
                    color: #065F46;
                    padding: 8px 16px;
                    border-radius: 20px;
                    font-size: 14px;
                    font-weight: 700;
                    margin-bottom: 16px;
                ">
                    <span>✅</span> 予測が一致しました
                </div>
                """
            ).strip()
            st.markdown(matched_badge_html, unsafe_allow_html=True)
        else:
            unmatched_badge_html = textwrap.dedent(
                """
                <div style="
                    display: inline-flex;
                    align-items: center;
                    gap: 8px;
                    background: #FFF7ED;
                    border: 1px solid #FED7AA;
                    color: #9A3412;
                    padding: 8px 16px;
                    border-radius: 20px;
                    font-size: 14px;
                    font-weight: 700;
                    margin-bottom: 16px;
                ">
                    <span>⚡</span> 予測と回答が異なりました
                </div>
                """
            ).strip()
            st.markdown(unmatched_badge_html, unsafe_allow_html=True)

        # 2つのカードを横並びで表示
        step1_col1, step1_col2 = st.columns(2)

        predicted_text = prediction.get("predicted_opinion_text", "")
        selected_text = pending_response.get("selected_opinion_text", "") or "該当する意見がない"
        user_correction = pending_response.get("correction_text", "")

        with step1_col1:
            step1_card1_html = textwrap.dedent(
                f"""
                <div style="
                    background: #EEF2FF;
                    border: 1px solid #C7D2FE;
                    border-radius: 14px;
                    padding: 18px 20px;
                    height: 100%;
                    box-sizing: border-box;
                ">
                    <div style="
                        display: flex;
                        align-items: center;
                        gap: 6px;
                        font-size: 14.5px;
                        font-weight: 700;
                        color: #3730A3;
                        margin-bottom: 10px;
                    ">
                        🤖 分身AIの予測
                    </div>
                    <div style="font-size: 14px; line-height: 1.65; color: #1F2937;">
                        {predicted_text}
                    </div>
                </div>
                """
            ).strip()
            if is_user_mode():
                st.info("**AIの予測**\n\n" + predicted_text)
            else:
                st.markdown(step1_card1_html, unsafe_allow_html=True)

        with step1_col2:
            correction_html = ""
            if user_correction:
                correction_html = f"""
                <div style="margin-top: 10px; padding-top: 8px; border-top: 1px dashed #CBD5E1; font-size: 12.5px; color: #475569;">
                    <strong style="color: #1F2937;">入力した補足・訂正：</strong><br>{user_correction}
                </div>
                """

            step1_card2_html = textwrap.dedent(
                f"""
                <div style="
                    background: #F0FDF4;
                    border: 1px solid #BBF7D0;
                    border-radius: 14px;
                    padding: 18px 20px;
                    height: 100%;
                    box-sizing: border-box;
                ">
                    <div style="
                        display: flex;
                        align-items: center;
                        gap: 6px;
                        font-size: 14.5px;
                        font-weight: 700;
                        color: #166534;
                        margin-bottom: 10px;
                    ">
                        👤 あなたの回答
                    </div>
                    <div style="font-size: 14px; line-height: 1.65; color: #1F2937;">
                        {selected_text}
                    </div>
                    {correction_html}
                </div>
                """
            ).strip()
            st.markdown(step1_card2_html, unsafe_allow_html=True)

        # ---------------------------------------------------------------------
        # 4-4. STEP 2｜あなたの意見を確定する
        # ---------------------------------------------------------------------
        step2_title_html = textwrap.dedent(
            """
            <div style="margin: 36px 0 14px 0;">
                <h2 style="font-size: 20px; font-weight: 700; color: #1F2937; margin: 0 0 4px 0;">
                    STEP 2 ｜ あなたの意見を確定する
                </h2>
                <p style="font-size: 13.5px; color: #475569; margin: 0;">
                    AIがあなたの回答を文章にまとめました。自分の考えと違う部分があれば修正してください。
                </p>
            </div>
            """
        ).strip()
        if is_user_mode():
            st.subheader("2. あなたの意見を確認")
        else:
            st.markdown(step2_title_html, unsafe_allow_html=True)

        if is_user_mode():
            render_opinion_editor(news_id, review_result["user_opinion"], feedback_locked)
        else:
            st.text_area(
                "AIが整理したあなたの意見",
                value=review_result["user_opinion"],
                height=120,
                key=f"review_user_opinion_{news_id}",
                    disabled=feedback_locked,
                help="必要に応じて修正できます",
            )
            st.caption("※修正する必要がなければ、そのままで構いません。")

        # ---------------------------------------------------------------------
        # 4-5. AIが推測した予測のずれの理由
        # ---------------------------------------------------------------------
        if is_user_mode():
            render_reason_input(news_id, feedback_locked)
        else:
            if is_matched:
                matched_reason_html = textwrap.dedent(
                    """
                    <div style="
                        background: #F0FDF4;
                        border: 1px solid #BBF7D0;
                        border-radius: 12px;
                        padding: 16px 20px;
                        margin-top: 24px;
                        margin-bottom: 12px;
                    ">
                        <div style="font-size: 14px; font-weight: 700; color: #166534; margin-bottom: 4px;">
                            🎯 予測と選択の一致
                        </div>
                        <div style="font-size: 13.5px; color: #1F2937;">
                            今回、AIの予測とあなたの選択は一致しました。
                        </div>
                    </div>
                    """
                ).strip()
                st.markdown(matched_reason_html, unsafe_allow_html=True)
                # 既存の保存処理で必要な値を保持（折りたたみで確認可能にする）
                with st.expander("AIによる分析理由を確認する", expanded=False):
                    st.text_area(
                        "予測とあなたの考えについての分析",
                        value=review_result["difference_reason"],
                        height=100,
                        key=f"review_difference_reason_{news_id}",
                    disabled=feedback_locked,
                    )
            else:
                diff_title_html = textwrap.dedent(
                    """
                    <div style="margin-top: 24px; margin-bottom: 8px;">
                        <span style="font-size: 14.5px; font-weight: 700; color: #1F2937;">
                            予測がずれた理由についてのAIの推測
                        </span>
                        <p style="font-size: 13px; color: #475569; margin: 2px 0 8px 0;">
                            AIが予測を外した理由について、次のように推測しています。違う部分があれば修正してください。
                        </p>
                    </div>
                    """
                ).strip()
                st.markdown(diff_title_html, unsafe_allow_html=True)
                st.text_area(
                    "予測とあなたの考えに違いが生じた理由",
                    value=review_result["difference_reason"],
                    height=120,
                    key=f"review_difference_reason_{news_id}",
                    disabled=feedback_locked,
                )
                st.caption("※修正する必要がなければ、そのままで構いません。")

        # ---------------------------------------------------------------------
        # 4-6. STEP 3｜AIが推測したあなたの価値観・判断傾向
        # ---------------------------------------------------------------------
        step3_title_html = textwrap.dedent(
            """
            <div style="margin: 36px 0 14px 0;">
                <h2 style="font-size: 20px; font-weight: 700; color: #1F2937; margin: 0 0 4px 0;">
                    STEP 3 ｜ AIが推測したあなたの価値観・判断傾向
                </h2>
                <p style="font-size: 13.5px; color: #475569; margin: 0;">
                    今回の回答から、AIがあなたの考え方の傾向を推測しました。内容が当てはまるか評価してください。
                </p>
            </div>
            """
        ).strip()
        if is_user_mode():
            st.subheader("3. あなたの考え方に近いですか？")
        else:
            st.markdown(step3_title_html, unsafe_allow_html=True)

        tendencies = prediction.get("inferred_tendencies", [])

        if not tendencies:
            st.info("現時点では、評価する判断傾向の仮説がありません。")

        for index, tendency in enumerate(tendencies):
            tendency_text = str(tendency)

            with st.container(border=True):
                # 上段：仮説ラベルと推測テキスト
                tendency_box_html = textwrap.dedent(
                    f"""
                    <div style="display: flex; align-items: center; gap: 8px; margin-bottom: 6px;">
                        <span style="
                            background: #EEF2FF;
                            color: #4338CA;
                            border: 1px solid #C7D2FE;
                            padding: 3px 10px;
                            border-radius: 12px;
                            font-size: 12px;
                            font-weight: 700;
                        ">💡 仮説 {index + 1}</span>
                    </div>
                    <div style="font-size: 15px; font-weight: 600; color: #1F2937; line-height: 1.5; margin-bottom: 12px;">
                        {tendency_text}
                    </div>
                    """
                ).strip()
                if is_user_mode():
                    st.caption(f"判断傾向 {index + 1}")
                    render_compact_text(tendency_text)
                else:
                    st.markdown(tendency_box_html, unsafe_allow_html=True)

                # 下段：評価ラジオボタン
                if is_user_mode():
                    rating = render_rating(f"tendency_rating_{news_id}_{index}", feedback_locked)
                else:
                    rating = st.radio(
                        "この推測はあなたに当てはまりますか？",
                        options=[
                            "合っている",
                            "一部合っている",
                            "違う",
                            "判断できない",
                        ],
                        index=None,
                        key=f"tendency_rating_{news_id}_{index}",
                    disabled=feedback_locked,
                        horizontal=True,
                    )

                if rating in ["一部合っている", "違う"]:
                    st.text_area(
                        "どこが違うか、あなたの考えを教えてください",
                        height=90,
                        key=f"tendency_correction_{news_id}_{index}",
                disabled=feedback_locked,
                        placeholder="例：〇〇という観点よりも、△△を重視しているため。",
                    )

        # ---------------------------------------------------------------------
        # 本人による新たな価値観・判断傾向の追加（自由記述・任意）
        # ---------------------------------------------------------------------
        st.markdown("<div style='margin-top: 24px;'></div>", unsafe_allow_html=True)
        with st.container(border=True):
            st.markdown(
                """
                <div style="font-size: 15px; font-weight: 700; color: #1F2937; margin-bottom: 4px;">
                    その他の価値観・判断傾向
                </div>
                <div style="font-size: 13px; color: #475569; margin-bottom: 12px;">
                    AIが提示した仮説以外に、今回の回答や訂正を通じて気づいた、ご自身の価値観・判断傾向はありますか？
                </div>
                """,
                unsafe_allow_html=True,
            )
            st.text_area(
                "ご自身の価値観・判断傾向（任意）",
                height=90,
                key=f"user_custom_value_{news_id}",
                disabled=feedback_locked,
                placeholder="例：新しい技術を導入する際は、効率性よりもまず弱者や初心者が取り残されないかを重視する。",
                label_visibility="collapsed",
            )

        # ---------------------------------------------------------------------
        # 4-7. 最終確定・保存エリア
        # ---------------------------------------------------------------------
        st.markdown("<hr style='margin: 36px 0 20px 0;'>", unsafe_allow_html=True)

        footer_col1, footer_col2 = st.columns([1, 2])

        with footer_col1:
            if st.button(
                "← 意見選択に戻る",
                key=f"back_to_opinion_{news_id}",
                disabled=save_locked,
                use_container_width=True,
            ):
                st.session_state.review_mode = False
                st.rerun()

        with footer_col2:
            saved_response = st.session_state.get("opinion_response") or {}
            correction_id = (
                saved_response.get("correction_id")
                if saved_response.get("news_id") == news_id
                else None
            )
            feedback_saved = (
                saved_response.get("feedback_saved", False)
                if correction_id
                else False
            )

            save_clicked = st.button(
                "保存済み" if feedback_saved else "この内容で確定して保存する ✨",
                type="primary",
                disabled=feedback_saved,
                key=f"final_save_{news_id}",
                use_container_width=True,
            )

        # 回答と価値観を保存し、失敗時には同じ内容で再試行する
        if save_clicked:
            with user_action('correction.save'):
                final_opinion = st.session_state.get(
                    f"review_user_opinion_{news_id}", ""
                ).strip()

                final_difference_reason = st.session_state.get(
                    f"review_difference_reason_{news_id}", ""
                ).strip()

                if is_user_mode():
                    final_difference_reason = st.session_state.get(f"participant_reason_text_{news_id}", "").strip()
                # Category is metadata only; never use it as the participant's reason.
                opinion_candidates = dict(opinion_candidates)
                opinion_candidates["participant_feedback"] = {
                    "category": st.session_state.get(f"participant_reason_category_{news_id}"),
                    "text": st.session_state.get(f"participant_reason_text_{news_id}", "").strip(),
                }

                # 仮説評価データの取得
                feedback_items = []
                missing_ratings = False
                missing_corrections = False

                for index, tendency in enumerate(tendencies):
                    rating = st.session_state.get(
                        f"tendency_rating_{news_id}_{index}"
                    )
                    if rating is None:
                        missing_ratings = True

                    correction = st.session_state.get(
                        f"tendency_correction_{news_id}_{index}", ""
                    )
                    if rating in ["一部合っている", "違う"] and not correction.strip():
                        missing_corrections = True

                    feedback_items.append({
                        "hypothesis_index": index + 1,
                        "ai_hypothesis": str(tendency),
                        "user_rating": rating or "",
                        "user_correction": (
                            correction.strip()
                            if rating in ["一部合っている", "違う"]
                            else ""
                        ),
                    })

                user_custom_value = st.session_state.get(
                    f"user_custom_value_{news_id}", ""
                ).strip()

                frozen = st.session_state.get("news_save_payload")
                if frozen and "feedback_items" in frozen:
                    final_opinion = frozen["final_opinion"]
                    final_difference_reason = frozen["final_difference_reason"]
                    feedback_items = frozen["feedback_items"]
                    user_custom_value = frozen["user_custom_value"]
                    missing_ratings = any(item["user_rating"] not in (
                        "合っている", "一部合っている", "違う", "判断できない",
                    ) for item in feedback_items)
                    missing_corrections = any(
                        item["user_rating"] in ("一部合っている", "違う")
                        and not item["user_correction"].strip() for item in feedback_items
                    )

                if not final_opinion:
                    st.warning("あなたの意見を入力してください。")
                elif missing_ratings:
                    st.warning("すべての価値観・判断傾向を評価してください。")
                elif missing_corrections:
                    st.warning("「一部合っている」「違う」を選択した項目について、考えの違う部分を入力してください。")
                elif not st.session_state.get("current_session_id"):
                    mark_action_failed()
                    st.error("セッションIDを取得できませんでした。")
                else:
                    if not save_locked:
                        st.session_state.news_save_payload = {
                            "user_id": st.session_state.user_id,
                            "session_id": st.session_state.current_session_id,
                            "news_id": news_id,
                            "final_opinion": final_opinion,
                            "final_difference_reason": final_difference_reason,
                            "opinion_candidates": opinion_candidates,
                            "feedback_items": feedback_items,
                            "user_custom_value": user_custom_value,
                        }
                    try:
                        owner = st.session_state.news_save_payload
                        # 再試行では最初に確定した文章と評価だけを使用する。
                        final_opinion = owner.get("final_opinion", final_opinion)
                        final_difference_reason = owner.get("final_difference_reason", final_difference_reason)
                        opinion_candidates = owner.get("opinion_candidates", opinion_candidates)
                        feedback_items = owner.get("feedback_items", feedback_items)
                        user_custom_value = owner.get("user_custom_value", user_custom_value)
                        validate_value_feedback(feedback_items)
                        if (owner["user_id"] != st.session_state.user_id
                                or owner["session_id"] != st.session_state.current_session_id
                                or owner["news_id"] != news_id):
                            raise ValueError("保存対象のユーザー・セッション・ニュースが一致しません。")
                        from correction_jobs import deferred_enabled
                        if deferred_enabled():
                            from correction_persistence import save_news_correction
                            correction_id = save_news_correction(
                                user_id=owner['user_id'], session_id=owner['session_id'], news=selected_news,
                                opinion_candidates=opinion_candidates, prediction=prediction,
                                response=pending_response, review=review_result, final_opinion=final_opinion,
                                final_reason=final_difference_reason, feedback_items=feedback_items, user_added=user_custom_value)
                            st.session_state.opinion_response = {
                                'correction_id': correction_id, 'news_id': news_id,
                                'feedback_saved': False, 'sheets_feedback_saved': True}
                        else:
                            # 回答本体の保存
                            if correction_id is None:
                                correction_id = save_correction(
                                    session_id=st.session_state.current_session_id,
                                    user_id=st.session_state.user_id,
                                    news_id=news_id,
                                    opinion_candidates=opinion_candidates,
                                    prediction=prediction,
                                    selected_opinion_id=pending_response[
                                        "selected_opinion_id"
                                    ],
                                    selected_opinion_text=pending_response[
                                        "selected_opinion_text"
                                    ],
                                    correction_text=pending_response[
                                        "correction_text"
                                    ],
                                    ai_generated_opinion=review_result[
                                        "user_opinion"
                                    ],
                                    user_final_opinion=final_opinion,
                                    ai_difference_reason=review_result[
                                        "difference_reason"
                                    ],
                                    user_final_difference_reason=final_difference_reason,
                                )

                                st.session_state.opinion_response = {
                                    "correction_id": correction_id,
                                    "news_id": news_id,
                                    "feedback_saved": False,
                                }

                            # Pinecone再試行時はGoogle Sheetsへの追記を繰り返さない。
                            if not st.session_state.opinion_response.get("sheets_feedback_saved"):
                                sheet_feedback = list(feedback_items)
                                if user_custom_value:
                                    sheet_feedback.append({
                                        "hypothesis_index": 0, "ai_hypothesis": "", "user_rating": "",
                                        "user_correction": user_custom_value,
                                    })
                                save_value_feedback(
                                    correction_id=correction_id,
                                    user_id=st.session_state.user_id,
                                    feedback_items=sheet_feedback,
                                )
                                st.session_state.opinion_response["sheets_feedback_saved"] = True

                            # Pineconeへ意見記憶の保存
                            article_title = selected_news.get("title", "")
                            article_category = selected_news.get("category", "")

                            memory_text = (
                                "【記事の話題】\n"
                                f"タイトル：{article_title}\n"
                                f"カテゴリ：{article_category}\n\n"
                                "【記事の中心争点】\n"
                                f"{opinion_candidates.get('main_issue', '')}\n\n"
                                "【記事の詳細要約】\n"
                                f"{article_summary}\n\n"
                                "【本人が最終確認した意見】\n"
                                f"{final_opinion}\n\n"
                                "【本人が確認した予測のずれの理由】\n"
                                f"{final_difference_reason}"
                            )

                            memory_metadata = {
                                "correction_id": correction_id,
                                "session_id": st.session_state.current_session_id,
                                "news_id": news_id,
                                "selected_opinion_id": str(
                                    pending_response["selected_opinion_id"]
                                ),
                            }

                            if schema_enabled():
                                persist_news_learning(
                                    user_id=st.session_state.user_id, correction_id=correction_id,
                                    session_id=st.session_state.current_session_id, news=selected_news,
                                    prediction=prediction, response=pending_response, review=review_result,
                                    final_opinion=final_opinion, final_reason=final_difference_reason,
                                    feedback_items=feedback_items, user_added=user_custom_value)

                            else:
                                try:
                                    save_memory(
                                        memory_id=f"correction-{correction_id}",
                                        user_id=st.session_state.user_id,
                                        memory_type="correction",
                                        text=memory_text,
                                        metadata=memory_metadata,
                                    )

                                    records = build_value_feedback_records(
                                        correction_id=correction_id,
                                        session_id=st.session_state.current_session_id,
                                        source="news", context_title=article_title, news_id=news_id,
                                        feedback_items=feedback_items, user_added=user_custom_value,
                                        ai_difference_reason=review_result["difference_reason"],
                                        user_final_difference_reason=final_difference_reason,
                                    )
                                    save_value_feedback_records(st.session_state.user_id, records)

                                    st.success("Pineconeへの保存が完了しました。")

                                except Exception as e:
                                    mark_action_failed()
                                    raise RuntimeError(f'Google Sheetsは保存済みですが、Pineconeへの保存に失敗しました：詳細は管理者にお問い合わせください。') from e

                        from experiment_usage import record_completed_usage
                        record_completed_usage(st.session_state.user_id, 'news_answer', st.session_state.current_session_id, news_id)
                        st.session_state.opinion_response["feedback_saved"] = True
                        st.session_state.value_review_completed_key = correction_id
                        st.session_state.pop("news_save_payload", None)
                        st.session_state.pop("news_save_error", None)
                        st.success("回答と価値観の評価をPostgreSQLに保存しました。")
                        st.rerun()

                    except Exception as e:
                        mark_action_failed()
                        st.session_state.news_save_error = f'保存に失敗しました。入力は保持されています。同じボタンで再試行してください：詳細は管理者にお問い合わせください。'
                        st.rerun()

        if feedback_saved:
            st.success("回答と価値観の評価は保存済みです。")


            st.markdown("<div style='margin-top: 16px;'></div>", unsafe_allow_html=True)
            if st.button("このニュースについて分身AI同士で話す →", type="primary", use_container_width=True, key="dlg_jump_from_avatar"):
                if st.session_state.get("dlg_session_id"):
                    st.session_state.app_mode = "dialogue"
                    st.rerun()
                st.session_state.app_mode = "dialogue"
                st.session_state.dlg_status = "setup"
                st.session_state.dlg_topic_data = {
                    "type": "news",
                    "title": selected_news.get("title", ""),
                    "summary": article_summary,
                    "text": f"ニュース「{selected_news.get('title', '')}」について",
                }
                # 直前に確定した意見を対話用セッションの前提として引き継ぐ
                final_op = st.session_state.get(f"review_user_opinion_{news_id}", "")
                if final_op:
                    st.session_state.dlg_session_corrections = [{
                        "msg_id": "initial_opinion",
                        "original_snippet": "ニュースに対する本人の初期意見",
                        "correction_text": f"本人が直前に確定した意見: {final_op}",
                        "timestamp": time.time(),
                    }]
                st.rerun()

        return

    # =========================================================================
    # 画面①：意見候補の生成と選択
    # =========================================================================
    opinion_candidates = st.session_state.get("opinion_candidates")

    # 意見候補がまだ生成されていない場合
    if opinion_candidates is None:
        init_avatar_box_html = textwrap.dedent(
            """
            <div style="
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 16px;
                padding: 40px 30px;
                text-align: center;
                margin: 20px 0;
                box-shadow: 0 4px 16px rgba(79, 70, 229, 0.05);
            ">
                <div style="font-size: 42px; margin-bottom: 12px;">🤔</div>
                <h2 style="font-size: 21px; font-weight: 700; color: #1F2937; margin-bottom: 8px;">
                    この記事について分身AIと一緒に考えましょう
                </h2>
                <p style="font-size: 14.5px; color: #475569; max-width: 560px; margin: 0 auto 24px auto;">
                    AIが記事の中心的な争点を抽出し、10個の意見候補を作成します。
                    また、過去の回答傾向をもとにあなたの意見を予測します。
                </p>
            </div>
            """
        ).strip()
        st.markdown(init_avatar_box_html, unsafe_allow_html=True)

        if st.button("分身AIの意見を生成する ✨", type="primary", use_container_width=True):
            with user_action('opinions.generate_predict'):
                try:
                    with st.spinner("この記事の中心的な争点と意見候補を考えています..."):
                        opinion_candidates = generate_opinion_candidates(selected_news)

                    st.session_state.opinion_candidates = opinion_candidates
                    st.session_state.opinion_prediction = None

                    try:
                        with st.spinner("分身AIがあなたの価値観と意見を予測しています..."):
                            prediction = predict_user_opinion(
                                user_id=st.session_state.user_id,
                                news=selected_news,
                                opinion_candidates=opinion_candidates,
                            )
                        st.session_state.opinion_prediction = prediction

                    except Exception as prediction_error:
                        mark_action_failed()
                        st.warning(
                            f'意見候補は生成できましたが、分身AIの予測に失敗しました：詳細は管理者にお問い合わせください。'
                        )

                    st.rerun()

                except Exception as e:
                    mark_action_failed()
                    st.error(f'意見候補の生成に失敗しました：詳細は管理者にお問い合わせください。')

        return

    # -------------------------------------------------------------------------
    # 4-2. 意見候補の表示（中心的な争点 ＆ 10個の意見）
    # -------------------------------------------------------------------------

    from opinion_structure import opinion_options as build_opinion_options
    opinion_options = build_opinion_options(opinion_candidates)
    opinion_options["none"] = "該当する意見がない"
    selection_key = f"opinion_selection_{news_id}"
    correction_key = f"opinion_correction_{news_id}"

    with st.container():
        selected_opinion_id = render_opinion_selector(opinion_candidates, selection_key, developer=not is_user_mode())
        prediction = st.session_state.get("opinion_prediction")
        if prediction is not None:
            st.info("**AIの予測**\n\n" + str(prediction.get("predicted_opinion_text", "")))
            if not is_user_mode():
                with st.expander("AIの予測理由", expanded=False):
                    st.write(prediction.get("prediction_reason", ""))

        correction_text = st.text_area(
            "選択した意見への訂正・補足、または自分の考え（任意）",
            placeholder=(
                "例：基本的には賛成だが、費用面については慎重に考えるべきだと思う。"
            ),
            height=120,
            key=correction_key,
        )

        already_saved = (
            st.session_state.get("opinion_response", {}).get("correction_id") is not None
            and st.session_state.get("opinion_response", {}).get("news_id") == news_id
        )

        submitted = st.button(
            "次へ進む（確認・訂正へ） →",
            type="primary",
            disabled=already_saved,
            use_container_width=True,
        )

    if submitted:
        with user_action('opinions.confirm_review'):
            if selected_opinion_id is None:
                st.warning("意見を1つ選択してください。")
            elif selected_opinion_id == "none" and not correction_text.strip():
                st.warning(
                    "該当する意見がない場合は、自分の考えを入力してください。"
                )
            elif not st.session_state.get("current_session_id"):
                mark_action_failed()
                st.error("セッションIDを取得できませんでした。")
            elif not st.session_state.get("opinion_prediction"):
                mark_action_failed()
                st.error("分身AIの意見予測を取得できませんでした。")
            else:
                selected_opinion_text = (
                    opinion_options.get(selected_opinion_id, "")
                    if selected_opinion_id != "none"
                    else ""
                )

                try:
                    with st.spinner("あなたの意見と予測のずれを分析しています..."):
                        review_result = generate_review(
                            news=selected_news,
                            selected_opinion_id=selected_opinion_id,
                            selected_opinion_text=selected_opinion_text,
                            correction_text=correction_text,
                            prediction=st.session_state.opinion_prediction,
                            opinion_candidates=opinion_candidates,
                            speech_style_id=get_speech_style(current_user_id)["preset_id"],
                        )

                    st.session_state.pending_opinion_response = {
                        "news_id": news_id,
                        "selected_opinion_id": selected_opinion_id,
                        "selected_opinion_text": selected_opinion_text,
                        "correction_text": correction_text.strip(),
                    }
                    st.session_state.review_result = review_result
                    st.session_state.review_mode = True
                    st.rerun()

                except Exception as e:
                    mark_action_failed()
                    st.error(f'確認用の文章生成に失敗しました：詳細は管理者にお問い合わせください。')
