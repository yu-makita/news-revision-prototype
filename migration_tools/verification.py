"""投入後の読み取り専用照合。SQLは固定表と安全な識別子から構築する。"""
import json
import re
import argparse
import sys
from collections import Counter
from pathlib import Path

from .prepare import load_backup
from .sheets_backup import digest, json_bytes, protected_directory


# 生成物全ファイルと元バックアップを照合してローカル成果物を読む関数
def load_artifacts(directory):
    directory = Path(directory).resolve()
    artifact = json.loads((directory / "artifacts.json").read_text(encoding="utf-8"))
    allowed = {"report.json", "001_supabase_schema.sql", "load.sql", "load.REVIEW_REQUIRED.sql", "verification.json"}
    if set(artifact["files"]) - allowed or not {"report.json", "001_supabase_schema.sql", "verification.json"}.issubset(artifact["files"]):
        raise ValueError("移行成果物の構成が不正です。")
    for name, sha in artifact["files"].items():
        if digest((directory / name).read_bytes()) != sha:
            raise ValueError("移行成果物のハッシュが不一致です。")
    source = Path(artifact["source_directory"])
    manifest, _ = load_backup(source)
    expected = json.loads((directory / "verification.json").read_text(encoding="utf-8"))
    if expected["snapshot_id"] != manifest["snapshot_id"] or artifact["snapshot_id"] != manifest["snapshot_id"]:
        raise ValueError("原本snapshot識別子が一致しません。")
    return artifact, expected


# SQL識別子を検証して引用する関数
def ident(value):
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", value):
        raise ValueError("SQL識別子が不正です。")
    return '"' + value + '"'


# 全列・全ID・版・評価・原文とセル原本を照合するSELECTを構築する関数
def build_checks(expected, schema_sql):
    checks = []
    for table in expected["tables"]:
        schema, name = table["table"].split(".")
        if schema not in ("app", "private"):
            raise ValueError("対象スキーマが不正です。")
        sql = "SELECT row_to_json(x)::text AS row FROM (SELECT " + ",".join(ident(c) for c in table["columns"])
        sql += " FROM " + ident(schema) + "." + ident(name) + ") x"
        checks.append({"name": table["table"], "sql": sql, "expected_rows": table["rows"]})
    checks.append({"name": "raw_cells_and_row_order", "sql": """
        SELECT row_to_json(x)::text AS row FROM (
          SELECT raw_row_id,batch_id,sheet_name,row_number,row_hash,
                 encode(sha256(convert_to(headers_json,'UTF8')),'hex') AS headers_sha256,
                 encode(sha256(convert_to(cells_json,'UTF8')),'hex') AS cells_sha256
          FROM private.migration_raw_rows
        ) x""", "expected_rows": expected["raw_rows"]})
    checks.append({"name": "source_files_byte_exact", "sql": """
        SELECT row_to_json(x)::text AS row FROM (
          SELECT file_name,sha256,encode(sha256(payload),'hex') AS actual_sha256
          FROM private.migration_source_files
        ) x""", "expected_rows": [{"file_name": n, "sha256": h, "actual_sha256": h}
                                    for n, h in expected["source_files"].items()]})
    tables = re.findall(r"CREATE TABLE ([a-z_]+\.[a-z_]+)\s*\(", schema_sql)
    checks.append({"name": "rls_enabled_all_tables", "sql": """
        SELECT row_to_json(x)::text AS row FROM (
          SELECT n.nspname||'.'||c.relname AS table_name,c.relrowsecurity AS enabled
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname IN ('app','private','rag') AND c.relkind IN ('r','p')
        ) x""", "expected_rows": [{"table_name": t, "enabled": True} for t in tables]})
    checks.append({"name": "security_invoker_views", "sql": """
        SELECT row_to_json(x)::text AS row FROM (
          SELECT c.relname AS view_name,COALESCE('security_invoker=true'=ANY(c.reloptions),false) AS invoker
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname='app' AND c.relkind='v'
        ) x""", "expected_rows": [{"view_name": v, "invoker": True} for v in
            ("current_corrections", "current_individual_values", "current_common_values")]})
    return checks


# 順序に依存せず重複件数も含めて完全比較し値をログへ出さない関数
def compare_rows(check, rows):
    expected = Counter(json.dumps(r, ensure_ascii=True, sort_keys=True) for r in check["expected_rows"])
    actual = Counter(json.dumps(r, ensure_ascii=True, sort_keys=True) for r in rows)
    return {"check": check["name"], "expected_count": sum(expected.values()),
            "actual_count": sum(actual.values()), "matches": expected == actual,
            "missing_rows": sum((expected - actual).values()), "extra_or_changed_rows": sum((actual - expected).values())}


# 同じ照合SQLをNodeの実PostgreSQL検証でも使えるようローカル出力する関数
def write_checks(directory):
    artifact, expected = load_artifacts(directory)
    schema = (Path(directory) / "001_supabase_schema.sql").read_text(encoding="utf-8")
    return build_checks(expected, schema)


# ローカル統合検証向けのSELECT期待値ファイルだけを生成する関数
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        protected_directory(args.output.parent)
        checks = write_checks(args.artifacts)
        with args.output.open("xb") as stream:
            stream.write(json_bytes(checks))
        print(json.dumps({"checks": len(checks), "output": str(args.output)}))
        return 0
    except Exception as exc:
        print("照合準備失敗: " + type(exc).__name__ + "（値は表示しません）", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
