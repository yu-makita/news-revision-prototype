"""Session data access and registered-participant persona access for the pilot."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

_registration = ContextVar("registration_access", default=False)
_shared_owner = ContextVar("shared_persona_owner", default=None)
_admin_subject = ContextVar("admin_subject", default=None)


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
    if write:
        from evaluation_context import assert_learning_allowed
        assert_learning_allowed()
    if not in_web_session() or _registration.get():
        return
    uid = actor()
    if is_admin() and _admin_subject.get() == user_id:
        return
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


def dialogue_partner_profiles(viewer_id):
    require_owner(viewer_id)
    from database import get_spreadsheet
    from postgres_storage import PostgresDatabase
    backend = get_spreadsheet()
    if isinstance(backend, PostgresDatabase):
        from psycopg.errors import UndefinedColumn
        with backend.connection() as conn:
            try:
                with conn.transaction():
                    rows = conn.execute("SELECT user_id,display_name,age,affiliation,position FROM app.participants WHERE user_id<>%s ORDER BY user_id", (viewer_id,)).fetchall()
            except UndefinedColumn:
                rows = [(row[0], "", row[1], "", "") for row in conn.execute(
                    "SELECT user_id,age FROM app.participants WHERE user_id<>%s ORDER BY user_id", (viewer_id,)).fetchall()]
        return [dict(zip(("user_id", "display_name", "age", "affiliation", "position"), row)) for row in rows]
    return [{key: row.get(key) or "" for key in ("user_id", "display_name", "age", "affiliation", "position")}
            for row in backend.worksheet("users").get_all_records()
            if row.get("user_id") and str(row["user_id"]).strip().upper() != viewer_id]


def dialogue_partner_ids(viewer_id):
    return [row["user_id"] for row in dialogue_partner_profiles(viewer_id)]


@contextmanager
def persona_access(owner_id):
    """Read a registered persona for dialogue; never grant permission to edit it."""
    if in_web_session() and owner_id != actor() and not (is_admin() and _admin_subject.get() == owner_id):
        viewer = actor()
        from database import user_exists
        if not viewer or not user_exists(owner_id):
            raise PermissionError("登録済みの対話相手を選択してください。")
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
    return bool(st.session_state.get("_admin_authenticated") is True
                or (actor() and st.session_state.get("_admin_user_id") == actor()))


@contextmanager
def admin_subject(user_id):
    """Explicit management scope; never changes participant identity."""
    require_admin()
    token = _admin_subject.set(user_id)
    try:
        yield
    finally:
        _admin_subject.reset(token)


def require_admin():
    if in_web_session() and not is_admin():
        raise PermissionError("管理者認証が必要です。")


def sign_in(user_id, *, preserve_admin=False):
    """Establish the session's selected ID; pilot login does not verify identity."""
    import streamlit as st
    # Drop prior participant caches, unfinished drafts and admin elevation.
    keep_admin = preserve_admin and is_admin()
    st.session_state.clear()
    st.session_state.update(user_id=user_id, _authenticated_user_id=user_id, ui_mode="ユーザー")
    if keep_admin:
        st.session_state._admin_authenticated = True
