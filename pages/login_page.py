import streamlit as st

from database import user_exists
from access_control import sign_in


def show_login_page():

    st.subheader("ログイン")
    st.caption("予備実験用：本人確認なしで参加者IDを利用します。IDを知る人は本人として利用できるため、本番公開向けの認証ではありません。")

    login_user_id = st.text_input(
        "参加者ID",
        placeholder="例：P0001",
    ).strip().upper()

    if st.button(
        "ログイン",
        type="primary",
    ):
        if not login_user_id:
            st.error("参加者IDを入力してください。")

        elif user_exists(login_user_id):
            sign_in(login_user_id)
            st.session_state.register_mode = False
            st.session_state.edit_profile = False
            st.rerun()

        else:
            st.error("参加者IDが見つかりません。")

    # Keep registration accessible without adding another control to the login form.
    if st.sidebar.button("新規登録"):
        st.session_state.register_mode = True
        st.rerun()
