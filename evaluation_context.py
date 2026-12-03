"""An explicit, non-learning execution boundary (never inferred from UI mode)."""
from contextlib import contextmanager
from contextvars import ContextVar

_evaluating = ContextVar('non_learning_evaluation', default=False)


def assert_learning_allowed():
    if _evaluating.get():
        raise PermissionError('評価実行中は学習データを保存・同期できません。')


@contextmanager
def evaluation_run(user_id, backend=None):
    from access_control import require_admin, admin_subject
    from database import get_spreadsheet
    require_admin()
    backend = backend or get_spreadsheet()
    token = _evaluating.set(True)
    try:
        with admin_subject(user_id), backend.connection() as conn:
            # Protect raw SQL too. All generation reads reuse this connection.
            # Must start at a clean transaction boundary; fail closed otherwise.
            if conn.info.transaction_status != 0:
                raise RuntimeError('評価生成は独立した読み取り専用接続で実行してください。')
            with conn.transaction():
                conn.execute('SET TRANSACTION READ ONLY')
                yield
    finally:
        _evaluating.reset(token)
