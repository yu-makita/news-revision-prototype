"""Salted login codes, persistent throttling and separate administrator elevation."""
import hashlib
import hmac
import secrets

ITERATIONS = 600_000


def password_hash(code):
    if not isinstance(code, str) or not 12 <= len(code) <= 256:
        raise ValueError("ログインコードは12〜256文字で入力してください。")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", code.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_code(code, encoded):
    try:
        algorithm, iterations, salt, expected = encoded.split("$")
        if algorithm != "pbkdf2_sha256" or not 100_000 <= int(iterations) <= 2_000_000 or len(code) > 256:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", code.encode(), bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError, AttributeError):
        return False


def set_login_code(backend, user_id, code):
    encoded = password_hash(code)
    with backend.transaction() as conn:
        conn.execute("""INSERT INTO private.participant_credentials(user_id,password_hash) VALUES(%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET password_hash=EXCLUDED.password_hash,
            failed_attempts=0,locked_until=NULL,updated_at=now()""", (user_id, encoded))


def authenticate(user_id, code):
    from database import get_spreadsheet
    with get_spreadsheet().transaction() as conn:
        row = conn.execute("""SELECT password_hash,failed_attempts,COALESCE(locked_until>now(),false)
            FROM private.participant_credentials WHERE user_id=%s FOR UPDATE""", (user_id,)).fetchone()
        if row is None:
            # Similar CPU cost for unknown IDs without exposing account existence.
            hashlib.pbkdf2_hmac("sha256", str(code)[:256].encode(), b"unknown-account", ITERATIONS)
            return False
        if row[2]:
            return False
        valid = verify_code(code, row[0])
        conn.execute("""UPDATE private.participant_credentials SET
            failed_attempts=CASE WHEN %s THEN 0 ELSE failed_attempts+1 END,
            locked_until=CASE WHEN %s THEN NULL WHEN failed_attempts>=4 THEN now()+interval '15 minutes' ELSE NULL END
            WHERE user_id=%s""", (valid, valid, user_id))
        return valid


def authenticate_admin(code):
    from runtime_settings import setting
    expected = setting("ADMIN_ACCESS_CODE", "")
    return bool(expected and hmac.compare_digest(str(code).encode(), str(expected).encode()))


def logout_admin():
    import streamlit as st
    for key in ("_admin_authenticated", "_admin_user_id", "admin_console", "admin_login_mode", "admin_password", "_news_ui_mode", "admin_experiment"):
        st.session_state.pop(key, None)
    st.session_state.ui_mode = "ユーザー"


def show_admin_login_page():
    import streamlit as st
    st.subheader("管理者ログイン")
    with st.form("admin_login_form", enter_to_submit=True, border=False):
        code = st.text_input("管理者パスワード", type="password", key="admin_password", autocomplete="current-password")
        submitted = st.form_submit_button("管理者としてログイン", type="primary")
    if submitted:
        if authenticate_admin(code):
            st.session_state._admin_authenticated = True
            st.session_state.admin_console = True
            st.session_state.admin_login_mode = False
            st.session_state.ui_mode = "開発者"
            st.session_state.pop("admin_password", None)
            st.rerun()
        else:
            st.error("認証できませんでした。")
    if st.button("通常ログインに戻る"):
        st.session_state.admin_login_mode = False
        st.session_state.pop("admin_password", None)
        st.rerun()


def render_admin_access():
    import streamlit as st
    from access_control import actor, is_admin
    from runtime_settings import setting
    if is_admin():
        if st.session_state.get("admin_console") or st.session_state.get("admin_experiment"):
            if st.sidebar.button("ニュース推薦の動作確認へ"):
                st.session_state.admin_console = False
                st.session_state.admin_experiment = False
                st.session_state.ui_mode = st.session_state.get("_news_ui_mode", "ユーザー")
                st.rerun()
        elif st.sidebar.button("研究データ管理"):
            st.session_state._news_ui_mode = st.session_state.get("ui_mode", "ユーザー")
            st.session_state.admin_console = True
            st.session_state.admin_experiment = False
            st.rerun()
        if st.session_state.get("admin_experiment") and st.sidebar.button("研究データ管理", key="experiment_back_console"):
            st.session_state.admin_experiment = False
            st.session_state.admin_console = True
            st.rerun()
        if not st.session_state.get("admin_experiment") and st.sidebar.button("実験モード", key="open_experiment_mode"):
            st.session_state.admin_experiment = True
            st.rerun()
        if st.sidebar.button("管理者ログアウト" if st.session_state.get("_admin_authenticated") else "管理者アクセスを終了"):
            logout_admin()
            st.rerun()
        return
    if not actor():
        return
    # Participant development access elevates this session without entering the research console.
    with st.sidebar.expander("開発者モードを使う"):
        with st.form("developer_auth_form", enter_to_submit=True, border=False):
            code = st.text_input("管理者コード", type="password", key="admin_access_code", autocomplete="current-password")
            submitted = st.form_submit_button("管理者として認証")
        if submitted:
            expected = setting("ADMIN_ACCESS_CODE", "")
            if expected and hmac.compare_digest(code.encode(), expected.encode()):
                st.session_state._admin_user_id = actor()
                st.session_state.pop("admin_access_code", None)
                st.query_params.pop("admin", None)
                st.rerun()
            else:
                st.error("認証できませんでした。")
