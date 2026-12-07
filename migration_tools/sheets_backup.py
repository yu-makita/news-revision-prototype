"""Sheets APIのGETだけで全シートのセル原本を保存する。秘密値は出力しない。"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKUP_ROOT = ROOT / "local_backups"
EXPECTED_SHEETS = (
    "users", "news_history", "sessions", "corrections", "value_feedback", "daily_news",
    "correction_evidence", "individual_values", "common_values", "common_value_feedback",
    "correction_revisions",
)
READONLY_SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
)


# 原本を変更せずJSONに直列化する関数
def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


# バイト列の照合用ハッシュを生成する関数
def digest(data):
    return hashlib.sha256(data).hexdigest()


# Gitで除外済みかつ未追跡のローカル専用領域を検証する関数
def protected_directory(directory):
    directory = Path(directory).resolve()
    directory.relative_to(BACKUP_ROOT.resolve())
    relative = directory.relative_to(ROOT).as_posix()
    # Windowsの環境モック復元で消える空値も、Git設定を含めそのまま渡す。
    # 設定の削除やsafe.directoryの変更で保護判定を回避しない。
    git_env = os.environ.copy()
    ignored = subprocess.run(["git", "check-ignore", "--quiet", "--", relative + "/probe.json"],
                             cwd=ROOT, capture_output=True, env=git_env)
    tracked = subprocess.run(["git", "ls-files", "--", "local_backups"], cwd=ROOT,
                             capture_output=True, check=True, env=git_env)
    if ignored.returncode != 0 or tracked.stdout:
        raise ValueError("バックアップ領域がGit除外済み・未追跡ではありません。")
    return directory


# セルのAPI表現から元の値を型を保って取得する関数
def cell_value(cell):
    value = cell.get("userEnteredValue", cell.get("effectiveValue", {}))
    for key in ("stringValue", "numberValue", "boolValue", "formulaValue"):
        if key in value:
            return value[key]
    return None


# セルの座標と空行を保持してAPIグリッドを行配列へ展開する関数
def extract_sheets(snapshot):
    result = []
    for sheet in snapshot.get("sheets", []):
        rows = {}
        for grid in sheet.get("data", []):
            start_row, start_col = grid.get("startRow", 0), grid.get("startColumn", 0)
            for offset, row in enumerate(grid.get("rowData", [])):
                cells = rows.setdefault(start_row + offset + 1, [])
                values = row.get("values", [])
                while len(cells) < start_col + len(values):
                    cells.append({})
                for col, cell in enumerate(values, start_col):
                    cells[col] = cell
        meaningful = [n for n, cells in rows.items() if any(
            any(k in c for k in ("userEnteredValue", "effectiveValue", "formattedValue", "note"))
            for c in cells)]
        last = max(meaningful, default=0)
        result.append({
            "properties": sheet["properties"],
            "headers": [cell_value(c) for c in rows.get(1, [])],
            "last_data_row": last,
            "rows": [{"row_number": n, "cells": rows.get(n, [])}
                     for n in range(1, last + 1)],
        })
    return result


# 値と数式と表示値を含むシート内容の比較ハッシュを作る関数
def content_digest(snapshot):
    return digest(json_bytes(extract_sheets(snapshot)))


# 2回の一括読取を保存して安定性と欠落をmanifestに記録する関数
def export_backup(spreadsheet, output):
    output = protected_directory(output)
    output.mkdir(parents=True, exist_ok=False)
    started = datetime.now(timezone.utc).isoformat()
    snapshots = []
    files = {}
    # 1要求に全シートを含める。書込APIは呼ばない。失敗時の途中ファイルも上書きしない。
    for name in ("snapshot.json", "verification_snapshot.json"):
        snapshot = spreadsheet.fetch_sheet_metadata(params={"includeGridData": "true"})
        data = json_bytes(snapshot)
        (output / name).write_bytes(data)
        files[name] = digest(data)
        snapshots.append(snapshot)
    sheets = extract_sheets(snapshots[0])
    names = [s["properties"]["title"] for s in sheets]
    rows_data = json_bytes(sheets)
    (output / "rows.json").write_bytes(rows_data)
    files["rows.json"] = digest(rows_data)
    manifest = {
        "format_version": 1, "snapshot_id": str(uuid.uuid4()),
        "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(),
        "spreadsheet_id": snapshots[0].get("spreadsheetId"),
        "files": files, "expected_sheets": list(EXPECTED_SHEETS),
        "missing_sheets": sorted(set(EXPECTED_SHEETS) - set(names)),
        "extra_sheets": sorted(set(names) - set(EXPECTED_SHEETS)),
        "stable_two_reads": content_digest(snapshots[0]) == content_digest(snapshots[1]),
        "consistency_note": "2回一致は観測上の安定性であり、稼働中DBのトランザクションsnapshot保証ではない。",
        "sheets": [{"name": s["properties"]["title"], "sheet_id": s["properties"]["sheetId"],
                    "last_data_row": s["last_data_row"],
                    "nonempty_data_rows": sum(any(cell_value(c) is not None for c in r["cells"])
                                              for r in s["rows"] if r["row_number"] > 1)}
                   for s in sheets],
    }
    (output / "manifest.json").write_bytes(json_bytes(manifest))
    return manifest


# 読取専用スコープで既存サービスアカウントの接続を作る関数
def connect_readonly(credentials_path, spreadsheet_id=None):
    import gspread
    from google.oauth2.service_account import Credentials
    if credentials_path.exists():
        credentials = Credentials.from_service_account_file(str(credentials_path), scopes=READONLY_SCOPES)
    else:
        import tomllib
        with (ROOT / ".streamlit" / "secrets.toml").open("rb") as stream:
            info = tomllib.load(stream)["google_service_account"]
        credentials = Credentials.from_service_account_info(info, scopes=READONLY_SCOPES)
    client = gspread.authorize(credentials)
    if spreadsheet_id:
        return client.open_by_key(spreadsheet_id)
    # 同名ファイルを誤って採用しない。
    matches = client.list_spreadsheet_files(title="news_revision_database")
    if len(matches) != 1:
        raise ValueError("同名スプレッドシートが一意でありません。--spreadsheet-idで指定してください。")
    return client.open_by_key(matches[0]["id"])


# 原文を出さず件数と実行結果だけを表示する関数
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, default=ROOT / "google_credentials.json")
    parser.add_argument("--spreadsheet-id")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    output = args.output or BACKUP_ROOT / ("sheets_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                                          + "_" + uuid.uuid4().hex[:8])
    try:
        sheet = connect_readonly(args.credentials, args.spreadsheet_id)
        manifest = export_backup(sheet, output)
        print(json.dumps({"backup_directory": str(output), "sheets": manifest["sheets"],
                          "missing_sheets": manifest["missing_sheets"],
                          "extra_sheets": manifest["extra_sheets"],
                          "stable_two_reads": manifest["stable_two_reads"]}, ensure_ascii=False))
        return 0 if not manifest["missing_sheets"] and manifest["stable_two_reads"] else 2
    except Exception as exc:
        # API例外の本文・URL・SQLパラメータには個人情報や資格情報が入り得る。
        print("バックアップ失敗: " + type(exc).__name__ + "（詳細値は表示しません）", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
