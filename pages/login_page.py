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
            from access_control import is_admin
            sign_in(login_user_id, preserve_admin=is_admin())
            st.session_state.register_mode = False
            st.session_state.edit_profile = False
            st.rerun()

        else:
            st.error("参加者IDが見つかりません。")

    if st.button("新規登録"):
        st.session_state.register_mode = True
        st.rerun()
    if st.button("管理者モードへ"):
        st.session_state.admin_login_mode = True
        st.rerun()
