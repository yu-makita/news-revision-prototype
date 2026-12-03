"""Narrow anonymous, read-only lookup: exact name+age and a unique result.

Never uses generic participant-list APIs, grants profile/admin access, or reads
or updates the retired recovery counter. The historical 008 table is retained.
"""
from dataclasses import dataclass

@dataclass(frozen=True)
class RecoveryResult:
    status: str
    user_id: str | None = None


def recover_participant_id(display_name, age, *, backend=None):
    from access_control import actor
    if actor() is not None:
        raise PermissionError('参加者IDの確認はログイン前に利用してください。')
    if (not isinstance(display_name,str) or not display_name.strip() or len(display_name.strip())>80
            or type(age) is not int or not 0 <= age <= 130):
        return RecoveryResult('invalid')
    from postgres_storage import PostgresDatabase
    backend = backend or PostgresDatabase()
    try:
        with backend.connection() as conn:
            matches = conn.execute('''SELECT user_id FROM app.participants
                WHERE btrim(display_name)=%s AND CASE
                    WHEN btrim(age) ~ '^[0-9]{1,3}$' THEN btrim(age)::integer
                    ELSE NULL END = %s
                ORDER BY user_id LIMIT 2''', (display_name.strip(),age)).fetchall()
            result = RecoveryResult('matched', matches[0][0]) if len(matches)==1 else RecoveryResult('not_found')
        return result
    except PermissionError:
        raise
    except Exception:
        return RecoveryResult('unavailable')  # Never expose SQL/PII/connection details.
