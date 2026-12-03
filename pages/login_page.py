import streamlit as st

from database import user_exists
from access_control import sign_in


def show_login_page():

    st.subheader("ログイン")
    st.caption("予備実験用：本人確認なしで参加者IDを利用します。IDを知る人は本人として利用できるため、本番公開向けの認証ではありません。")

    with st.form("participant_login_form", enter_to_submit=True, border=False):
        login_user_id = st.text_input(
            "参加者ID",
            placeholder="例：P0001",
            key="participant_login_id",
            autocomplete="off",
        ).strip().upper()
        submitted = st.form_submit_button("ログイン", type="primary")

    if submitted:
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

    if st.button("新規登録", type="secondary"):
        st.session_state.register_mode = True
        st.rerun()
    # Native tertiary buttons provide navigation callbacks without URL/session
    # hacks; style only these application-owned containers as quiet text links.
    st.markdown('''<style>
    .st-key-login_aux_links button {font-size:0.85rem!important;min-height:1.75rem!important;
      padding:0!important;background:transparent!important;border:none!important;box-shadow:none!important;}
    .st-key-login_aux_links button p {font-size:0.85rem!important;color:#64748B!important;font-weight:400!important;}
    .st-key-login_aux_links button:hover p {color:#4F46E5!important;text-decoration:underline;}
    .st-key-login_aux_links button:focus-visible {outline:2px solid #4F46E5;outline-offset:2px;}
    </style>''',unsafe_allow_html=True)
    with st.container(key="login_aux_links"):
        forgotten = st.button("参加者IDをお忘れの場合",type="tertiary",key="open_id_recovery")
        admin = st.button("管理者モードへ",type="tertiary",key="open_admin_login")
    if forgotten:
        st.session_state.participant_id_recovery_mode = True
        st.session_state.pop("participant_id_recovery_result",None)
        st.rerun()
    if admin:
        st.session_state.admin_login_mode = True
        st.rerun()
