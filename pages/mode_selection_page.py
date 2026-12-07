
import streamlit as st


# モード選択画面を表示する関数
def show_mode_selection_page():
    st.subheader("利用するモードを選択してください")

    st.write(
        "ニュース推薦・意見訂正、または分身AI同士の対話を選択できます。"
    )

    col1, col2 = st.columns(2, gap="large")

    with col1:
        with st.container(border=True):
            st.markdown("### ニュース推薦・意見訂正")
            st.write(
                "ニュースの推薦を受け、分身AIが予測した意見を訂正します。"
            )

            if st.button(
                "ニュース推薦を開始",
                type="primary",
                use_container_width=True,
            ):
                st.session_state.app_mode = "news"
                st.rerun()

    with col2:
        with st.container(border=True):
            st.markdown("### 分身AI同士の対話")
            st.write(
                "自分と他の参加者の分身AIが、ニュースなどの話題について議論します。"
            )

            if st.button(
                "対話モードへ",
                use_container_width=True,
            ):
                st.session_state.app_mode = "dialogue"
                st.rerun()

    with st.container(border=True):
        st.markdown("### 実験モード")
        st.write("T0からT3まで、ニュース訂正と本人らしさの評価を進めます。中断後も保存済みの続きから再開できます。")
        if st.button("実験を開始・再開", key="open_participant_experiment", use_container_width=True):
            st.session_state.app_mode = "experiment"
            st.rerun()

    st.divider()

    st.caption(f"ログイン中の参加者ID：{st.session_state.user_id}")

    if st.button("ログアウト"):
        st.session_state.user_id = None
        st.session_state.app_mode = None
        st.session_state.avatar_mode = False
        st.session_state.edit_profile = False
        st.session_state.recommendation_result = None
        st.rerun()
