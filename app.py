import streamlit as st
from runtime_settings import bootstrap_streamlit, validate_public_configuration
bootstrap_streamlit()
from participant_ui import render_mode_switch, is_user_mode, preserve_mode_inputs
from pages.login_page import show_login_page
from pages.register_page import show_register_page, show_registration_complete_page
from pages.home_page import show_home_page
from pages.edit_profile_page import show_edit_profile_page
from pages.avatar_page import show_avatar_page
from pages.mode_selection_page import show_mode_selection_page
from pages.dialogue_page import show_dialogue_page
from pages.value_review import render_common_value_review, render_deferred_status
from pages.correction_ui import render_correction_editor


# ==========================================
# ページ設定
# ==========================================
st.set_page_config(
    page_title="ニュース推薦・分身AI",
    page_icon="📰",
    layout="wide",
)

try:
    validate_public_configuration()
except Exception:
    st.error("公開設定が未完了です。管理者がSecretsと接続設定を確認してください。")
    st.stop()

from access_control import actor, is_admin
if st.session_state.get("user_id") and actor() is None:
    st.session_state.clear()
from participant_auth import render_admin_access
preserve_mode_inputs()
# Detach evaluation widgets before navigating to another screen/slot.
for key in list(st.session_state):
    if key.startswith("experiment_") and not isinstance(st.session_state[key], bool):
        st.session_state[key] = st.session_state[key]
render_admin_access()
if not (is_admin() and (st.session_state.get("admin_console") or st.session_state.get("admin_experiment"))):
    render_mode_switch()

# ==========================================
# アプリ全体のアクセントカラー
# ==========================================
st.markdown(
    """
    <style>
    :root {
        --primary-color: #4F46E5;
    }

    /* 入力中のフォーム枠 */
    div[data-baseweb="input"]:focus-within,
    div[data-baseweb="select"]:focus-within {
        border-color: #4F46E5 !important;
        box-shadow: 0 0 0 1px #4F46E5 !important;
    }

    /* multiselectで選択した項目 */
    span[data-baseweb="tag"] {
        background-color: #4F46E5 !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ==========================================
# session_state 初期設定
# ==========================================
if "user_id" not in st.session_state:
    st.session_state.user_id = None

if "register_mode" not in st.session_state:
    st.session_state.register_mode = False

if "edit_profile" not in st.session_state:
    st.session_state.edit_profile = False

if "recommendation_result" not in st.session_state:
    st.session_state.recommendation_result = None

if "avatar_mode" not in st.session_state:
    st.session_state.avatar_mode = False

if "app_mode" not in st.session_state:
    st.session_state.app_mode = None

# ==========================================
# アプリタイトル
# ==========================================
if not (is_admin() and (st.session_state.get("admin_console") or st.session_state.get("admin_experiment"))):
    st.title("ニュース推薦・分身AI")
    st.write("ユーザー情報をもとに、興味を持ちそうなニュースを推薦します。")


# ==========================================
# 画面切り替え
# ==========================================

# 未ログイン
from access_control import is_admin
if is_admin() and st.session_state.get("admin_experiment"):
    from pages.experiment_page import show_experiment_page
    show_experiment_page()
elif is_admin() and st.session_state.get("admin_console"):
    from pages.admin_page import show_admin_page
    show_admin_page()
elif st.session_state.get("admin_login_mode"):
    from participant_auth import show_admin_login_page
    show_admin_login_page()
elif actor() and st.session_state.get("new_user_id") == actor():
    show_registration_complete_page()
elif actor() is None and st.session_state.get("participant_id_recovery_mode"):
    from pages.participant_id_recovery_page import show_participant_id_recovery_page
    show_participant_id_recovery_page()
elif st.session_state.user_id is None:

    # 新規登録画面
    if st.session_state.register_mode:
        show_register_page()

    # ログイン画面
    else:
        show_login_page()


# 本人の実験評価は通常の価値観確認UIより前に独立して表示する。
elif actor() and st.session_state.get("app_mode") == "experiment":
    from pages.experiment_page import show_experiment_page
    show_experiment_page()

# ログイン済み
else:
    if st.sidebar.button("プロフィール設定", key="open_profile_settings"):
        st.session_state.edit_profile = True
        st.rerun()
    if st.session_state.pop("profile_updated", False):
        st.success("プロフィールを保存しました。")
    # 保存後の画面遷移による再実行でも、本人に完了通知を一度だけ表示する。
    save_notice = st.session_state.pop("save_completion_notice", None)
    if save_notice and save_notice["user_id"] == st.session_state.user_id:
        st.success(save_notice["message"])

    if not is_user_mode():
        render_deferred_status(st.session_state.user_id)
        render_correction_editor(st.session_state.user_id)
    render_common_value_review(st.session_state.user_id, st.session_state.get("value_review_completed_key"))

    # モード未選択
    if st.session_state.edit_profile:
        show_edit_profile_page()
    elif st.session_state.app_mode is None:
        show_mode_selection_page()

    # ニュース推薦・意見訂正モード
    elif st.session_state.app_mode == "news":

        # 登録情報変更画面
        if st.session_state.edit_profile:
            show_edit_profile_page()

        # 分身AIによる意見予測・訂正画面
        elif st.session_state.avatar_mode:
            show_avatar_page()

        # ニュース推薦ホーム画面
        else:
            show_home_page()

    # 分身AI同士の対話モード
    elif st.session_state.app_mode == "dialogue":
        show_dialogue_page()
