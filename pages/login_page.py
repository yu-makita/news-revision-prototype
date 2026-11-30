import streamlit as st

from participant_auth import authenticate
from access_control import sign_in


def show_login_page():

    st.subheader("ログイン")

    login_user_id = st.text_input(
        "参加者ID",
        placeholder="例：P0001",
    ).strip().upper()
    login_code = st.text_input("ログインコード", type="password", key="participant_login_code")

    if st.button(
        "ログイン",
        type="primary",
    ):
        if not login_user_id:
            st.error("参加者IDを入力してください。")

        elif authenticate(login_user_id, login_code):
            sign_in(login_user_id)
            st.session_state.register_mode = False
            st.session_state.edit_profile = False
            st.rerun()

        else:
            st.error("参加者IDまたはログインコードを確認してください。繰り返し失敗した場合は15分後にお試しください。")

    st.write("初めて利用する方")

    if st.button("新規登録"):
        st.session_state.register_mode = True
        st.rerun()
