import streamlit as st
import uuid

from database import register_user
from user_form import show_user_registration_form
from participant_auth import valid_invite
from access_control import sign_in


def show_register_page():

    # 左上の戻るボタン
    if st.button(
        "← ログイン画面に戻る",
        key="back_to_login_from_register",
    ):
        st.session_state.register_mode = False
        st.rerun()

    # 新規登録フォーム
    user_profile = show_user_registration_form()
    invite = st.text_input("登録招待コード", type="password", key="registration_invite")
    access_code = st.text_input("ログインコード（12文字以上）", type="password", key="registration_login_code")
    confirmation = st.text_input("ログインコードの確認", type="password", key="registration_login_confirmation")

    st.write("")

    # 登録ボタンを中央に配置
    left, center, right = st.columns([2, 1, 2])

    with center:
        if st.button(
            "登録する",
            type="primary",
            use_container_width=True,
        ):
            if not valid_invite(invite):
                st.error("登録招待コードを確認してください。")
                return
            if not 12 <= len(access_code) <= 256 or access_code != confirmation:
                st.error("12〜256文字のログインコードを、確認欄にも同じ内容で入力してください。")
                return
            # 新しい参加者IDを発行
            if (st.session_state.get("pending_registration_profile") != user_profile
                    or not st.session_state.get("pending_registration_request")):
                st.session_state.pending_registration_profile = user_profile
                st.session_state.pending_registration_request = uuid.uuid4().hex
            new_user_id = register_user(user_profile, st.session_state.pending_registration_request, access_code=access_code)
            st.session_state.pop("pending_registration_profile", None)
            st.session_state.pop("pending_registration_request", None)
            st.session_state.pop("registration_speech_style", None)

            # ログイン状態にする
            sign_in(new_user_id)
            st.session_state.register_mode = False
            st.session_state.edit_profile = False

            # 登録完了画面を表示するために保存
            st.session_state.new_user_id = new_user_id

            st.rerun()
