"""Researcher-only CLI; never exposed through the web UI.

python deploy_admin.py issue-code --user-id P0001 --apply
python deploy_admin.py grant-dialogue --owner P0001 --viewer P0002 --apply
"""
import argparse
from pathlib import Path
import re
import secrets
import uuid


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    issue = sub.add_parser("issue-code")
    issue.add_argument("--user-id", required=True)
    issue.add_argument("--reset", action="store_true")
    issue.add_argument("--apply", action="store_true", required=True)
    grant = sub.add_parser("grant-dialogue")
    grant.add_argument("--owner", required=True)
    grant.add_argument("--viewer", required=True)
    grant.add_argument("--apply", action="store_true", required=True)
    args = parser.parse_args(argv)
    identifiers = [args.user_id] if args.command == "issue-code" else [args.owner, args.viewer]
    if any(not re.fullmatch(r"P\d+", value) for value in identifiers):
        parser.error("参加者IDはPと数字で指定してください。")
    from runtime_settings import configure_certificate
    configure_certificate()
    from postgres_storage import PostgresDatabase
    backend = PostgresDatabase()
    if args.command == "issue-code":
        from participant_auth import set_login_code
        directory = Path(__file__).parent / ".local_credentials"
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / f"{args.user_id}-{uuid.uuid4().hex}.txt"
        code = secrets.token_urlsafe(24)
        with backend.transaction() as conn:
            existing = conn.execute("SELECT user_id FROM private.participant_credentials WHERE user_id=%s FOR UPDATE", (args.user_id,)).fetchone()
            if existing and not args.reset:
                raise ValueError("コードは設定済みです。変更する場合は--resetを指定してください。")
            set_login_code(backend, args.user_id, code)
        with path.open("x", encoding="utf-8") as target:
            target.write(f"参加者ID: {args.user_id}\nログインコード: {code}\n")
        path.chmod(0o600)
        print(f"コードをGit除外済みのローカルファイルに保存しました: {path}")
    else:
        if args.owner == args.viewer:
            parser.error("異なる参加者を指定してください。")
        with backend.transaction() as conn:
            conn.execute("""INSERT INTO app.avatar_sharing_grants
                (grant_id,owner_user_id,viewer_user_id,scope,granted_at)
                VALUES(%s,%s,%s,'{"dialogue":true}'::jsonb,now())""",
                (uuid.uuid4(), args.owner, args.viewer))
        print("指定した相手との対話共有を許可しました。相互共有は逆方向も別途設定してください。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("設定できませんでした。接続・マイグレーション・対象IDを確認してください。秘密値は表示しません。")
        raise SystemExit(1)
