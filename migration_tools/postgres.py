"""Supabase PostgreSQLの接続確認・照合・明示承認後の原子的投入。通常は読み取り専用。"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

from .sheets_backup import ROOT, digest, json_bytes, protected_directory
from .verification import build_checks, compare_rows, load_artifacts

PG_NAMES = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD", "PGPASSFILE",
            "PGSSLMODE", "PGSSLROOTCERT", "PGCONNECT_TIMEOUT")


# 環境変数とGit除外設定から接続情報を読み、値はログへ出さない関数
def connection_settings():
    from dotenv import dotenv_values
    values = {}
    for name in (ROOT / ".env", ROOT / "migration_tools" / ".env"):
        if name.exists():
            values.update({k: v for k, v in dotenv_values(name).items() if v is not None})
    values.update(os.environ)
    dsn = values.get("SUPABASE_DB_DSN")
    if dsn:
        from psycopg.conninfo import conninfo_to_dict
        settings = conninfo_to_dict(dsn)
    else:
        settings = {k[2:].lower(): values[k] for k in PG_NAMES if values.get(k)}
        if "database" in settings:
            settings["dbname"] = settings.pop("database")
        if "connect_timeout" not in settings:
            settings["connect_timeout"] = values.get("PGCONNECT_TIMEOUT", "15")
    settings.setdefault("port", "5432")
    settings.setdefault("dbname", "postgres")
    settings.setdefault("sslmode", "verify-full")
    settings.setdefault("connect_timeout", "15")
    settings["application_name"] = "news_revision_migration"
    return settings


# パスワードを含まず接続先と不足設定だけを返す関数
def public_settings(settings):
    host = settings.get("host", "")
    # URL全体や複数接続先をhostへ誤入力しても資格情報が表示されないよう拒否する。
    if host and not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("PGHOSTには単一のホスト名を指定してください。")
    port = str(settings.get("port", "5432"))
    if not port.isdigit():
        raise ValueError("ポート設定が不正です。")
    database = settings.get("dbname", "postgres")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", database):
        raise ValueError("データベース名が不正です。")
    missing = [k for k in ("host", "user") if not settings.get(k)]
    if not settings.get("password") and not settings.get("passfile"):
        missing.append("password_or_passfile")
    placeholders = [k for k, v in settings.items() if str(v).startswith("REPLACE_")]
    return {"host": host or None, "port": int(port), "database": database,
            "sslmode": settings["sslmode"], "missing": missing, "placeholders": placeholders,
            "target": f"{host}:{port}/{database}" if host else None}


# 接続作成とプール作成で共通の接続設定・TLS条件を検証する関数
def validate_connection_settings(settings):
    public = public_settings(settings)
    if public["missing"] or public["placeholders"]:
        raise ValueError("接続設定が未完了です。")
    if settings["sslmode"] != "verify-full":
        raise ValueError("リモート接続はPGSSLMODE=verify-fullが必要です。")
    # 起動オプション等の予期しないDSNパラメータを取り込まない。
    allowed = {"host", "port", "dbname", "user", "password", "passfile", "sslmode", "sslrootcert",
               "connect_timeout", "application_name"}
    if set(settings) - allowed:
        raise ValueError("接続設定に未対応のパラメータがあります。")


# 設定とTLS条件を検証してDB接続を作る関数
def connect(settings):
    validate_connection_settings(settings)
    import psycopg
    return psycopg.connect(**settings, autocommit=True)


# 書込を禁止したトランザクションで接続先・空きスキーマ・必要権限を確認する関数
def inspect_target(conn, settings):
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL statement_timeout='30s'")
        dbname, oid, version, can_create = conn.execute("""
            SELECT current_database(),(SELECT oid::text FROM pg_database WHERE datname=current_database()),
                   current_setting('server_version_num')::integer,
                   has_database_privilege(current_user,current_database(),'CREATE')
        """).fetchone()
        roles = [r[0] for r in conn.execute("SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated')").fetchall()]
        auth_ok = conn.execute("SELECT to_regprocedure('auth.uid()') IS NOT NULL AND to_regclass('auth.users') IS NOT NULL").fetchone()[0]
        auth_privileges = bool(auth_ok and conn.execute("""
            SELECT has_schema_privilege(current_user,'auth','USAGE')
               AND has_table_privilege(current_user,'auth.users','REFERENCES')
               AND has_function_privilege(current_user,'auth.uid()','EXECUTE')
        """).fetchone()[0])
        conflicts = [r[0] for r in conn.execute("SELECT nspname FROM pg_namespace WHERE nspname IN ('app','private','rag')").fetchall()]
        tls = (conn.pgconn.ssl_in_use,)
        blockers = []
        if version < 150000:
            blockers.append("PostgreSQL_15_or_newer_required")
        if not can_create:
            blockers.append("database_create_privilege_required")
        if set(roles) != {"anon", "authenticated"} or not auth_ok:
            blockers.append("Supabase_auth_prerequisites_missing")
        if not auth_privileges:
            blockers.append("Supabase_auth_reference_privileges_required")
        if conflicts:
            blockers.append("destination_schema_already_exists")
        if not tls or not tls[0]:
            blockers.append("verified_TLS_required")
    return {"target": public_settings(settings)["target"], "database": dbname, "database_oid": oid,
            "server_version_num": version, "existing_target_schemas": conflicts, "blockers": blockers,
            "read_only": True, "remote_writes": 0}


# 検証済み成果物と対象DBを紐付けた書込前確認レポートを新規保存する関数
def preflight(conn, settings, directory, output):
    artifact, expected = load_artifacts(directory)
    report = inspect_target(conn, settings)
    report.update(snapshot_id=artifact["snapshot_id"], artifact_manifest_hash=digest((Path(directory) / "artifacts.json").read_bytes()),
                  local_apply_ready=artifact["apply_ready"],
                  operations={"create_schemas": ["private", "app", "rag"],
                              "source_sheet_rows": {s: len(next(t["rows"] for t in expected["tables"] if t["table"] == name))
                                                    for s, name in expected["sheet_tables"].items()},
                              "source_files": len(expected["source_files"]), "raw_rows": len(expected["raw_rows"]),
                              "google_sheets_writes": 0, "pinecone_writes": 0})
    protected_directory(Path(output).parent)
    with Path(output).open("xb") as stream:
        stream.write(json_bytes(report))
    return report


# SQLファイルの外側トランザクションだけを除き一括投入で使用する関数
def transaction_body(text):
    pattern = r"\A(?:--[^\n]*\n)*BEGIN;\r?\n"
    match = re.match(pattern, text)
    suffix = "COMMIT;\r\n" if text.endswith("COMMIT;\r\n") else "COMMIT;\n"
    if not match or not text.endswith(suffix):
        raise ValueError("想定外のSQLトランザクション形式です。")
    return text[match.end():-len(suffix)]


# 全照合SELECTを同じ読取専用snapshotで実行して値を含まない結果を返す関数
def verify_connection(conn, directory):
    _, expected = load_artifacts(directory)
    ddl = (Path(directory) / "001_supabase_schema.sql").read_bytes().decode("utf-8")
    checks = build_checks(expected, ddl)
    results = []
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL statement_timeout='120s'")
        for item in checks:
            rows = [json.loads(r[0]) for r in conn.execute(item["sql"]).fetchall()]
            results.append(compare_rows(item, rows))
    return {"snapshot_id": expected["snapshot_id"], "read_only": True, "checks": results,
            "all_match": all(r["matches"] for r in results)}


# 明示確認済み接続先に限りDDLと原本投入を単一トランザクションで実行する関数
def apply_approved(conn, settings, directory, plan_path, confirm_target):
    directory = Path(directory)
    artifact, expected = load_artifacts(directory)
    if not artifact["apply_ready"] or "load.sql" not in artifact["files"]:
        raise ValueError("ローカル移行検査が未完了です。")
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    current = inspect_target(conn, settings)
    if (current["blockers"] or plan["blockers"] or not plan["local_apply_ready"]
            or confirm_target != current["target"] or plan["target"] != current["target"]
            or plan["database_oid"] != current["database_oid"] or plan["database"] != current["database"]
            or plan["snapshot_id"] != artifact["snapshot_id"]
            or plan["artifact_manifest_hash"] != digest((directory / "artifacts.json").read_bytes())):
        raise ValueError("接続先・成果物・承認前レポートが一致しません。")
    ddl = (directory / "001_supabase_schema.sql").read_bytes().decode("utf-8")
    schema = transaction_body(ddl)
    # textモードの改行正規化でSQLリテラル内の元CRLFを変えない。
    load = transaction_body((directory / "load.sql").read_bytes().decode("utf-8"))
    with conn.transaction():
        conn.execute("SET LOCAL lock_timeout='10s'")
        conn.execute("SET LOCAL statement_timeout='10min'")
        conn.execute("SELECT pg_advisory_xact_lock(724190820)")
        conn.execute(schema, prepare=False)
        conn.execute(load, prepare=False)
        # COMMIT前にも照合し、不一致ならDDLを含めて全体をROLLBACKする。
        for item in build_checks(expected, ddl):
            rows = [json.loads(r[0]) for r in conn.execute(item["sql"]).fetchall()]
            if not compare_rows(item, rows)["matches"]:
                raise ValueError("COMMIT前の照合が不一致です。")
    return {"snapshot_id": artifact["snapshot_id"], "target": current["target"],
            "verified_before_commit": True, "committed": True}


# 接続確認・読取照合を標準にし書込は明示フラグを必須にする関数
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check-config", "preflight", "verify", "apply"))
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--confirm-target")
    parser.add_argument("--acknowledge-remote-write", action="store_true")
    args = parser.parse_args(argv)
    try:
        # 禁止されている段階ではapplyフラグを付けず、接続前に停止できる。
        if args.command == "apply" and (not args.acknowledge_remote_write or not args.plan or not args.confirm_target):
            raise ValueError("実書込には別途承認と明示フラグが必要です。")
        settings = connection_settings()
        public = public_settings(settings)
        if args.command == "check-config":
            print(json.dumps({**public, "network_connections": 0}, ensure_ascii=False))
            return 0 if not public["missing"] and not public["placeholders"] else 2
        if not args.artifacts:
            raise ValueError("--artifactsが必要です。")
        if args.command in ("preflight", "verify") and not args.output:
            raise ValueError("--outputが必要です。")
        with connect(settings) as conn:
            if args.command == "preflight":
                result = preflight(conn, settings, args.artifacts, args.output)
            elif args.command == "verify":
                result = verify_connection(conn, args.artifacts)
                protected_directory(args.output.parent)
                with args.output.open("xb") as stream:
                    stream.write(json_bytes(result))
            else:
                result = apply_approved(conn, settings, args.artifacts, args.plan, args.confirm_target)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if not result.get("blockers") and result.get("all_match", True) else 2
    except Exception as exc:
        # DBエラーDETAIL・接続文字列・SQL本文・パラメータは出力しない。
        print(json.dumps({"failed": True, "type": type(exc).__name__, "sqlstate": getattr(exc, "sqlstate", None)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
