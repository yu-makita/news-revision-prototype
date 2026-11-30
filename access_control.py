"""Server-side participant ownership and explicit, revocable persona sharing."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

_registration = ContextVar("registration_access", default=False)
_shared_owner = ContextVar("shared_persona_owner", default=None)


def in_web_session():
    from streamlit.runtime.scriptrunner import get_script_run_ctx
    return get_script_run_ctx(suppress_warning=True) is not None


def actor():
    if not in_web_session():
        return None
    import streamlit as st
    uid = st.session_state.get("_authenticated_user_id")
    return uid if uid and uid == st.session_state.get("user_id") else None


def registration_in_progress():
    return _registration.get()


def require_owner(user_id, *, write=False):
    if not in_web_session() or _registration.get():
        return
    uid = actor()
    if uid and (uid == user_id or (not write and _shared_owner.get() == user_id)):
        return
    raise PermissionError("この参加者のデータにはアクセスできません。")


def registration_access(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        token = _registration.set(True)
        try:
            return function(*args, **kwargs)
        finally:
            _registration.reset(token)
    return wrapped


def shared_partner_ids(viewer_id):
    require_owner(viewer_id)
    from database import get_spreadsheet
    with get_spreadsheet().connection() as conn:
        return [row[0] for row in conn.execute("""SELECT DISTINCT owner_user_id FROM app.avatar_sharing_grants
            WHERE viewer_user_id=%s AND revoked_at IS NULL AND scope->>'dialogue'='true'""", (viewer_id,)).fetchall()]


@contextmanager
def persona_access(owner_id):
    if in_web_session() and owner_id != actor():
        viewer = actor()
        if not viewer or owner_id not in shared_partner_ids(viewer):
            raise PermissionError("この分身AIとの対話は許可されていません。")
    token = _shared_owner.set(owner_id)
    try:
        yield
    finally:
        _shared_owner.reset(token)


def shared_persona_read(function):
    @wraps(function)
    def wrapped(user_id, *args, **kwargs):
        with persona_access(user_id):
            return function(user_id, *args, **kwargs)
    return wrapped


def is_admin():
    if not in_web_session():
        return False
    import streamlit as st
    return bool(actor() and st.session_state.get("_admin_user_id") == actor())


def require_admin():
    if in_web_session() and not is_admin():
        raise PermissionError("管理者認証が必要です。")


def sign_in(user_id):
    import streamlit as st
    # Drop prior participant caches, unfinished drafts and admin elevation.
    st.session_state.clear()
    st.session_state.update(user_id=user_id, _authenticated_user_id=user_id, ui_mode="ユーザー")
