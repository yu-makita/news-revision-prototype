"""バックアップだけを入力に検査・SQLを生成する。外部DBへ接続するコードは持たない。"""
import argparse
import hashlib
import json
import sys
import uuid
from collections import Counter, defaultdict
from pathlib import Path

from .schema import (ALIASES, COLUMNS, JSON_FIELDS, KEYS, MIN_COLUMNS, TABLES, UUID_NAMESPACE)
from .sheets_backup import (BACKUP_ROOT, ROOT, cell_value, content_digest, digest,
                            extract_sheets, json_bytes, protected_directory)

NS = uuid.UUID(UUID_NAMESPACE)
NONBLOCKING_DISPOSITIONS = {
    "explicit_header_alias_or_trailing_blank": "preserve_header_and_explicit_alias",
    "unresolved_feedback_reference": "preserve_value_and_unresolved_reference",
    "multiple_selection_events": "preserve_all_events_defer_current_selection",
}


# 入力出典に対して再実行しても同じ技術IDを発行する関数
def technical_id(*parts):
    return str(uuid.uuid5(NS, json.dumps(parts, ensure_ascii=False)))


# 初期版の互換IDを既存stable_idと同じ方式で導出する関数
def initial_revision_id(user_id, correction_id):
    data = json.dumps((user_id, correction_id, "initial"), ensure_ascii=False, sort_keys=True)
    return "cr-" + hashlib.sha256(data.encode("utf-8")).hexdigest()[:32]


# manifestの全ファイルを検証し改変・不完全なバックアップを拒否する関数
def load_backup(directory):
    directory = Path(directory).resolve()
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format_version") != 1:
        raise ValueError("未知のバックアップ形式です。")
    if set(manifest["files"]) != {"snapshot.json", "verification_snapshot.json", "rows.json"}:
        raise ValueError("バックアップの必須ファイルが揃っていません。")
    for name, expected in manifest["files"].items():
        if digest((directory / name).read_bytes()) != expected:
            raise ValueError("バックアップのハッシュ不一致です。")
    snapshot = json.loads((directory / "snapshot.json").read_text(encoding="utf-8"))
    verification = json.loads((directory / "verification_snapshot.json").read_text(encoding="utf-8"))
    sheets = json.loads((directory / "rows.json").read_text(encoding="utf-8"))
    if sheets != extract_sheets(snapshot):
        raise ValueError("行展開結果が原本と一致しません。")
    if (not manifest.get("stable_two_reads") or manifest.get("missing_sheets")
            or content_digest(snapshot) != content_digest(verification)):
        raise ValueError("11シートの安定したバックアップが揃っていません。")
    if not set(COLUMNS).issubset({s["properties"]["title"] for s in sheets}):
        raise ValueError("必須シートが欠落しています。")
    return manifest, sheets


# 数式の評価値をテキスト投影し、数式自体は原本に保持する関数
def projected_text(cell):
    if "errorValue" in cell.get("effectiveValue", {}):
        raise ValueError("formula_error")
    value = cell_value(cell)
    if "formulaValue" in cell.get("userEnteredValue", {}):
        effective = cell.get("effectiveValue", {})
        value = next((effective[k] for k in ("stringValue", "numberValue", "boolValue") if k in effective), None)
    if value is None:
        return None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


# 値を出力せず行参照だけを持つ検査レポートと移行可能行を作る関数
def inspect_sheets(manifest, sheets):
    issues, records, raw_rows = [], defaultdict(list), []
    blocked = set()

    # 元行番号を参照して不整合を記録する関数
    def issue(name, row, code, severity="error", field=None):
        entry = {"sheet": name, "row_number": row, "code": code, "severity": severity}
        if field:
            entry["field"] = field
        issues.append(entry)
        if severity == "error":
            blocked.add((name, row))

    for sheet in sheets:
        name = sheet["properties"]["title"]
        headers = sheet["headers"]
        mapped = [ALIASES.get(name, {}).get(h, h) for h in headers]
        expected = COLUMNS.get(name, [])
        # APIは末尾の書式だけのセルも返し得る。末尾空見出しは比較だけから除く。
        while mapped and mapped[-1] is None:
            mapped.pop()
        minimum = MIN_COLUMNS.get(name, len(expected))
        header_ok = (name in COLUMNS and minimum <= len(mapped) <= len(expected)
                     and mapped == expected[:len(mapped)])
        if not header_ok:
            issue(name, 1, "unknown_sheet" if name not in COLUMNS else "header_mismatch")
        elif mapped != headers:
            issue(name, 1, "explicit_header_alias_or_trailing_blank", "warning")
        for row in sheet["rows"]:
            number, cells = row["row_number"], row["cells"]
            row_id = technical_id(manifest["snapshot_id"], sheet["properties"]["sheetId"], number)
            raw_rows.append({"id": row_id, "sheet": name, "row_number": number,
                             "headers": headers, "cells": cells})
            if number == 1 or not any(cell_value(c) is not None or c.get("note") for c in cells):
                continue
            if not header_ok:
                issue(name, number, "unmapped_header")
                continue
            if any(cell_value(c) is not None for c in cells[len(mapped):]):
                issue(name, number, "data_without_header")
            try:
                data = {column: projected_text(cells[i]) if i < len(cells) else None
                        for i, column in enumerate(mapped)}
            except ValueError:
                issue(name, number, "formula_error")
                continue
            rec = {"raw_row_id": row_id, "sheet": name, "row_number": number, "data": data}
            records[name].append(rec)
            for field, value in data.items():
                if value is not None and "\x00" in value:
                    issue(name, number, "postgres_text_nul", field=field)
                if field in JSON_FIELDS and value:
                    try:
                        parsed = json.loads(value)
                        expected_type = dict if field == "opinion_candidates_json" else list
                        if not isinstance(parsed, expected_type):
                            raise ValueError()
                        if field == "evidence_ids" and any(not isinstance(v, str) for v in parsed):
                            raise ValueError()
                        if field == "contexts" and any(not isinstance(v, dict) for v in parsed):
                            raise ValueError()
                    except (ValueError, TypeError):
                        issue(name, number, "invalid_json_structure", field=field)
            required = set(KEYS.get(name, ()))
            if name in ("sessions", "news_history"):
                required.add("session_id")
            if name == "news_history":
                required.add("news_id")
            for key in sorted(required):
                if data.get(key) in (None, ""):
                    issue(name, number, "missing_key", field=key)
            if name not in ("daily_news",) and not data.get("user_id"):
                issue(name, number, "missing_user_id")
            if name in ("correction_evidence", "correction_revisions", "individual_values"):
                kind = data.get("final_type")
                if kind not in (None, "", "unknown", "value", "style", "content", "news_opinion"):
                    issue(name, number, "invalid_final_type")
                if kind == "news_opinion" and name == "correction_evidence" and data.get("source_type") != "news":
                    issue(name, number, "news_type_source_mismatch")
                if data.get("input_kind") not in (None, "", "replacement", "instruction"):
                    issue(name, number, "invalid_input_kind")
                if data.get("selected_type") not in (None, "", "unknown", "value", "style", "content"):
                    issue(name, number, "invalid_selected_type")

    for name, keys in KEYS.items():
        groups = defaultdict(list)
        for rec in records[name]:
            groups[tuple(rec["data"].get(k) for k in keys)].append(rec)
        for group in groups.values():
            if len(group) > 1:
                for rec in group:
                    issue(name, rec["row_number"], "duplicate_key")
    # 研究上同一slotの複数評価を勝手に統合しない。
    slots = defaultdict(list)
    for rec in records["value_feedback"]:
        slots[tuple(rec["data"].get(k) for k in ("user_id", "correction_id", "hypothesis_index"))].append(rec)
    for group in slots.values():
        if len(group) > 1:
            for rec in group:
                issue("value_feedback", rec["row_number"], "duplicate_feedback_slot")

    # 不適格な参照先を含む依存行も固定点まで隔離し、別ユーザーへ繋げない。
    for _ in range(sum(map(len, records.values())) + 1):
        before = len(blocked)
        good = {n: [r for r in rs if (n, r["row_number"]) not in blocked] for n, rs in records.items()}
        users = {r["data"]["user_id"] for r in good.get("users", [])}
        identities = {(r["data"]["user_id"], r["data"]["correction_id"])
                      for n in ("corrections", "correction_evidence") for r in good.get(n, [])}
        roots = {(r["data"]["user_id"], r["data"]["correction_id"])
                 for r in good.get("correction_evidence", [])}
        common = {(r["data"]["user_id"], r["data"]["common_value_id"])
                  for r in good.get("common_values", [])}
        for name, rs in good.items():
            for rec in rs:
                d, number = rec["data"], rec["row_number"]
                if name != "daily_news" and d.get("user_id") not in users:
                    issue(name, number, "missing_participant")
                if name in ("value_feedback", "individual_values", "correction_revisions"):
                    required = roots if name == "correction_revisions" else identities
                    if (d.get("user_id"), d.get("correction_id")) not in required:
                        issue(name, number, "missing_owned_correction")
                if name == "common_value_feedback" and (d.get("user_id"), d.get("common_value_id")) not in common:
                    issue(name, number, "missing_owned_common_value")
        if before == len(blocked):
            break

    valid = {n: [r for r in rs if (n, r["row_number"]) not in blocked] for n, rs in records.items()}
    # 版チェーンや根拠不整合は原本取り込みを妨げず、派生head作成だけを停止する。
    projections, projection_issues = build_versions(valid)
    issues.extend(projection_issues)
    bad_revision_numbers = {row for name, row in blocked if name == "correction_revisions" and row > 1}
    rejected_roots = {(r["data"].get("user_id"), r["data"].get("correction_id"))
                      for r in records["correction_revisions"] if r["row_number"] in bad_revision_numbers}
    mapped_bad_numbers = {r["row_number"] for r in records["correction_revisions"] if r["row_number"] in bad_revision_numbers}
    unmapped_revision = mapped_bad_numbers != bad_revision_numbers
    if bad_revision_numbers:
        for key in ("heads", "versions"):
            projections[key] = [v for v in projections[key]
                                if not unmapped_revision and (v["user_id"], v["correction_id"]) not in rejected_roots]
    inspect_references(records, valid, issues)
    for item in issues:
        item["disposition"] = (NONBLOCKING_DISPOSITIONS.get(item["code"], "requires_review")
                               if item["severity"] != "error" else "requires_review")
    counts = {s["properties"]["title"]: {
        "physical_rows_including_header": len(s["rows"]),
        "records": sum(r["row_number"] > 1 and any(cell_value(c) is not None or c.get("note") for c in r["cells"])
                       for r in s["rows"]),
        "mapped_records": len(records.get(s["properties"]["title"], [])),
        "projectable_rows": len(valid.get(s["properties"]["title"], [])),
        "quarantined_rows": len({r for n, r in blocked if n == s["properties"]["title"] and r > 1}),
    } for s in sheets}
    report = {"snapshot_id": manifest["snapshot_id"], "counts": counts, "issues": issues,
              "issue_counts": dict(Counter(i["code"] for i in issues)),
              "error_count": sum(i["severity"] == "error" for i in issues),
              "projection_heads": len(projections["heads"]),
              "note": "エラー行も原本層に全件保持。分類・確認状態・本文の自動修正はしない。"}
    return report, raw_rows, valid, projections


# 初期原本と追記順から互換現在版を構築し分岐を拒否する関数
def build_versions(records):
    versions, heads, issues = [], {}, []
    invalid = set()
    revision_keys = {}
    for rec in records.get("correction_evidence", []):
        d = rec["data"]
        key = (d["user_id"], d["correction_id"])
        revision = d.get("revision_id") or initial_revision_id(*key)
        fields = dict(d)
        fields.update(selected_type=d.get("selected_type") or "unknown", final_type=d.get("final_type") or "unknown",
                      input_kind=d.get("input_kind") or ("instruction" if d.get("final_type") == "style" else "replacement"),
                      updated_at=d.get("updated_at") or d.get("created_at"), revision_id=revision, revision_number=0)
        item = {"version_id": technical_id("version", *key, revision), "user_id": key[0], "correction_id": key[1],
                "runtime_revision_id": revision, "parent_version_id": None, "sequence_no": 0,
                "source_raw_row_id": rec["raw_row_id"], "derived_initial": not bool(d.get("revision_id")),
                "effective_fields": fields}
        versions.append(item)
        heads[key] = item
        runtime_key = (key[0], revision)
        if runtime_key in revision_keys:
            invalid.update((key, revision_keys[runtime_key]))
            issues.append({"sheet": "correction_evidence", "row_number": rec["row_number"],
                           "code": "duplicate_runtime_revision", "severity": "error"})
        revision_keys[runtime_key] = key
    for rec in records.get("correction_revisions", []):
        d = rec["data"]
        key = (d["user_id"], d["correction_id"])
        parent = heads.get(key)
        try:
            sequence = int(d.get("revision_number", ""))
        except (ValueError, TypeError):
            sequence = -1
        if (not parent or key in invalid or d.get("parent_revision_id") != parent["runtime_revision_id"]
                or sequence != parent["sequence_no"] + 1
                or (key[0], d["revision_id"]) in revision_keys
                or (d.get("final_type") == "news_opinion" and parent["effective_fields"].get("source_type") != "news")):
            invalid.add(key)
            issues.append({"sheet": "correction_revisions", "row_number": rec["row_number"],
                           "code": "invalid_revision_chain", "severity": "error"})
            continue
        fields = dict(parent["effective_fields"])
        for field in ("final_type", "user_corrected_text", "input_kind", "user_final_opinion", "user_reason",
                      "updated_at", "revision_id", "revision_number", "confirmed_value"):
            fields[field] = d.get(field)
        fields["has_user_correction"] = True
        item = {"version_id": technical_id("version", *key, d["revision_id"]), "user_id": key[0],
                "correction_id": key[1], "runtime_revision_id": d["revision_id"],
                "parent_version_id": parent["version_id"], "sequence_no": sequence,
                "source_raw_row_id": rec["raw_row_id"], "derived_initial": False, "effective_fields": fields}
        versions.append(item)
        heads[key] = item
        revision_keys[(key[0], d["revision_id"])] = key
    # 原本が隔離された版を含む訂正を旧初期版へフォールバックさせない。
    return {"versions": [v for v in versions if (v["user_id"], v["correction_id"]) not in invalid],
            "heads": [v for k, v in heads.items() if k not in invalid]}, issues


# 重要関連と確認状態を変更せず不足をレポートする関数
def inspect_references(records, valid, issues):
    roots = {(r["data"]["user_id"], r["data"]["correction_id"]): r["data"]
             for r in valid.get("correction_evidence", [])}
    common_feedback = {(r["data"]["user_id"], r["data"]["common_feedback_id"]): r["data"]
                       for r in valid.get("common_value_feedback", [])}
    feedback = {(r["data"]["user_id"], r["data"]["feedback_id"]) for r in valid.get("value_feedback", [])}
    sessions = {(r["data"].get("user_id"), r["data"].get("session_id")) for n in ("sessions", "news_history")
                for r in valid.get(n, [])}
    news = {r["data"].get("news_id") for n in ("daily_news", "news_history") for r in valid.get(n, [])}
    url_groups = defaultdict(list)
    session_groups = defaultdict(list)
    for name in ("daily_news", "news_history"):
        for rec in valid.get(name, []):
            if rec["data"].get("news_id") and rec["data"].get("url"):
                url_groups[rec["data"]["news_id"]].append(rec)
    for group in url_groups.values():
        if len({r["data"]["url"] for r in group}) > 1:
            for rec in group:
                issues.append({"sheet": rec["sheet"], "row_number": rec["row_number"],
                               "code": "news_identity_url_conflict", "severity": "warning"})
    for rec in valid.get("sessions", []):
        session_groups[(rec["data"].get("user_id"), rec["data"].get("session_id"))].append(rec)
    for group in session_groups.values():
        if len(group) > 1:
            for rec in group:
                issues.append({"sheet": "sessions", "row_number": rec["row_number"],
                               "code": "multiple_selection_events", "severity": "warning"})
    for name, rs in records.items():
        for rec in rs:
            d = rec["data"]
            codes = []
            if name in ("corrections", "correction_evidence"):
                if d.get("news_id") and d["news_id"] not in news:
                    codes.append("unresolved_news_reference")
                if d.get("session_id") and d.get("source_type") != "dialogue" and (d.get("user_id"), d["session_id"]) not in sessions:
                    codes.append("unresolved_session_reference")
            if name == "individual_values" and (d.get("user_id"), d.get("feedback_id")) not in feedback:
                if not str(d.get("feedback_id", "")).startswith("revision-feedback-"):
                    codes.append("unresolved_feedback_reference")
            if name in ("individual_values", "common_values"):
                try:
                    evidence = json.loads(d.get("evidence_ids") or "[]")
                    if any((d.get("user_id"), cid) not in roots for cid in evidence if isinstance(cid, str)):
                        codes.append("unresolved_evidence_reference")
                    if name == "common_values" and len(set(evidence)) < 2:
                        codes.append("common_evidence_less_than_two")
                except (ValueError, TypeError):
                    continue  # invalid_json_structureは検査済み。原本は変更しない。
            if name == "common_values" and d.get("latest_feedback_id"):
                event = common_feedback.get((d.get("user_id"), d["latest_feedback_id"]))
                if not event or event.get("common_value_id") != d.get("common_value_id"):
                    codes.append("unresolved_latest_common_feedback")
            for code in codes:
                issues.append({"sheet": name, "row_number": rec["row_number"], "code": code, "severity": "warning"})


# SQL文字列を引用符依存なしのUTF-8バイト表現で安全に生成する関数
def sql_value(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=True, sort_keys=True)
    if "\x00" in str(value):
        raise ValueError("PostgreSQLのtextにNULは格納できません。原本層を使用してください。")
    return "'" + str(value).replace("'", "''") + "'"


# 固定定義の表・列にだけINSERTを生成する関数
def insert_sql(table, data):
    columns = ", ".join('"' + column + '"' for column in data)
    return "INSERT INTO " + table + " (" + columns + ") VALUES (" + ", ".join(sql_value(v) for v in data.values()) + ");\n"


# 原本全行と検証済み業務行を一括トランザクションSQLにする関数
def generate_sql(directory, manifest, raw_rows, valid, projections, report, expected=None):
    # SQLと同じデータ構造から照合用期待値を採取する関数
    def emit(table, data):
        if expected is not None and table != "private.migration_raw_rows":
            expected.setdefault(table, []).append(dict(data))
        return insert_sql(table, data)

    batch = manifest["snapshot_id"]
    statements = ["-- 個人情報を含む。Git管理・共有・ログ出力は禁止。\nBEGIN;\nSET LOCAL standard_conforming_strings = on;\n",
                  "SELECT pg_advisory_xact_lock(724190820);\n",
                  "-- 同じbatchの再実行はPKで停止し、既存原本を上書きしない。\n"]
    statements.append(emit("private.migration_batches", {
        "batch_id": batch, "manifest_json": json.dumps(manifest, ensure_ascii=True),
        "manifest_hash": digest((directory / "manifest.json").read_bytes()), "report_json": json.dumps(report, ensure_ascii=True)}))
    for name in manifest["files"]:
        data = (directory / name).read_bytes()
        statements.append("INSERT INTO private.migration_source_files(batch_id,file_name,sha256,payload) VALUES ("
                          + sql_value(batch) + "," + sql_value(name) + "," + sql_value(digest(data))
                          + ",decode('" + data.hex() + "','hex'));\n")
    for row in raw_rows:
        statements.append(emit("private.migration_raw_rows", {
            "raw_row_id": row["id"], "batch_id": batch, "sheet_name": row["sheet"],
            "row_number": row["row_number"], "headers_json": json.dumps(row["headers"], ensure_ascii=True),
            "cells_json": json.dumps(row["cells"], ensure_ascii=True), "row_hash": digest(json_bytes(row["cells"]))}))
    for ordinal, issue in enumerate(report["issues"]):
        statements.append(emit("private.migration_issues", {"issue_id": technical_id(batch, "issue", ordinal),
            "batch_id": batch, "sheet_name": issue["sheet"], "row_number": issue["row_number"],
            "code": issue["code"], "severity": issue["severity"], "details_json": json.dumps(issue, ensure_ascii=True)}))
    identities = {}
    for name in ("correction_evidence", "corrections"):
        for rec in valid.get(name, []):
            d = rec["data"]
            identities.setdefault((d["user_id"], d["correction_id"]), rec["raw_row_id"])
    # FK順に業務表へ投入。未対応列もprivate原本には常に残る。
    for name in COLUMNS:
        if name == "news_history":
            for (uid, cid), raw_id in sorted(identities.items()):
                statements.append(emit("app.correction_identities", {"user_id": uid, "correction_id": cid, "raw_row_id": raw_id}))
        for rec in valid.get(name, []):
            data = {column: rec["data"].get(column) for column in COLUMNS[name]}
            data.update(raw_row_id=rec["raw_row_id"], import_batch_id=batch, source_ordinal=rec["row_number"])
            if name in ("news_history", "sessions", "daily_news"):
                data["event_id"] = technical_id(batch, name, rec["row_number"])
            statements.append(emit("app." + TABLES[name], data))
    for version in projections["versions"]:
        data = dict(version)
        data["effective_fields"] = json.dumps(data["effective_fields"], ensure_ascii=True)
        statements.append(emit("app.correction_versions", data))
    for head in projections["heads"]:
        statements.append(emit("app.correction_heads", {"user_id": head["user_id"], "correction_id": head["correction_id"],
                                                              "current_version_id": head["version_id"]}))
    # 根拠リンクは元JSONと元版をそのまま参照する。現版への自動付替えはしない。
    version_map = {(v["user_id"], v["correction_id"], v["runtime_revision_id"]): v["version_id"]
                   for v in projections["versions"]}
    for rec in valid.get("individual_values", []):
        d = rec["data"]
        feedback_exists = any(f["data"].get("user_id") == d["user_id"]
                              and f["data"].get("feedback_id") == d.get("feedback_id")
                              for f in valid.get("value_feedback", []))
        feedback_id = d.get("feedback_id")
        resolution = ("matched" if feedback_exists else "no_reference" if not feedback_id
                      else "revision_derived" if feedback_id.startswith("revision-feedback-")
                      else "unresolved_legacy_reference")
        statements.append(emit("app.individual_value_feedback_links", {
            "user_id": d["user_id"], "individual_value_id": d["individual_value_id"],
            "legacy_feedback_id_raw": feedback_id,
            "matched_feedback_id": feedback_id if feedback_exists else None, "resolution_status": resolution}))
        for position, cid in enumerate(json.loads(d.get("evidence_ids") or "[]")):
            if (d["user_id"], cid) not in identities:
                continue
            statements.append(emit("app.individual_value_evidence", {
                "user_id": d["user_id"], "individual_value_id": d["individual_value_id"], "source_position": position,
                "correction_id": cid, "version_id": version_map.get((d["user_id"], cid, d.get("correction_revision_id")))}))
    feedback_groups = defaultdict(list)
    for rec in valid.get("common_value_feedback", []):
        d = rec["data"]
        feedback_groups[(d["user_id"], d["common_value_id"])].append(d)
    for rec in valid.get("common_values", []):
        d = rec["data"]
        events = feedback_groups.get((d["user_id"], d["common_value_id"]), [])
        if events and d.get("latest_feedback_id") == events[-1]["common_feedback_id"]:
            statements.append(emit("app.common_value_heads", {"user_id": d["user_id"],
                "common_value_id": d["common_value_id"], "latest_feedback_id": d["latest_feedback_id"]}))
        contexts = {c.get("correction_id"): c for c in json.loads(d.get("contexts") or "[]")
                    if isinstance(c.get("correction_id"), str)}
        for position, cid in enumerate(json.loads(d.get("evidence_ids") or "[]")):
            if (d["user_id"], cid) not in identities:
                continue
            context = contexts.get(cid, {})
            statements.append(emit("app.common_value_evidence", {"user_id": d["user_id"],
                "common_value_id": d["common_value_id"], "source_position": position, "correction_id": cid,
                "version_id": version_map.get((d["user_id"], cid, context.get("revision_id"))),
                "context_title": context.get("context_title"), "context_text": context.get("context_text")}))
    # 属性に競合があっても原本イベントは全て残す。identityのURLは一意に確定する場合だけ補助設定。
    articles = defaultdict(list)
    sessions = defaultdict(list)
    for name in ("daily_news", "news_history"):
        for rec in valid.get(name, []):
            if rec["data"].get("news_id"):
                articles[rec["data"]["news_id"]].append(rec)
    for news_id, group in sorted(articles.items()):
        urls = {r["data"]["url"] for r in group if r["data"].get("url")}
        statements.append(emit("app.news_articles", {"news_id": news_id, "url": next(iter(urls)) if len(urls) == 1 else None,
                                                          "origin_raw_row_id": group[0]["raw_row_id"]}))
    for name in ("sessions", "news_history"):
        for rec in valid.get(name, []):
            d = rec["data"]
            if d.get("user_id") and d.get("session_id"):
                sessions[(d["user_id"], d["session_id"])].append(rec)
    for (uid, sid), group in sorted(sessions.items()):
        timestamps = {r["data"]["created_at"] for r in group if r["data"].get("created_at")}
        statements.append(emit("app.news_sessions", {"user_id": uid, "session_id": sid,
            "internal_session_id": technical_id("news-session", uid, sid),
            "created_at_raw": next(iter(timestamps)) if len(timestamps) == 1 else None}))
        choices = [r for r in group if r["sheet"] == "sessions"]
        if choices:
            statements.append(emit("app.news_selection_resolutions", {"user_id": uid, "session_id": sid,
                "event_count": len(choices), "resolution_status": "unique" if len(choices) == 1 else "ambiguous_history"}))
        if len(choices) == 1:
            statements.append(emit("app.news_session_heads", {"user_id": uid, "session_id": sid,
                "selection_event_id": technical_id(batch, "sessions", choices[0]["row_number"])}))
    statements.append("COMMIT;\n")
    return "".join(statements)


# SQL投入後に原文・全列・全ID・物理順・派生関連を照合する期待値を構築する関数
def build_verification(manifest, raw_rows, expected):
    empty_columns = {
        **{"app." + TABLES[n]: cols + ["raw_row_id", "import_batch_id", "source_ordinal"]
           + (["event_id"] if n in ("news_history", "sessions", "daily_news") else [])
           for n, cols in COLUMNS.items()},
        "app.correction_identities": ["user_id", "correction_id", "raw_row_id"],
        "app.correction_versions": ["version_id", "user_id", "correction_id", "runtime_revision_id"],
        "app.correction_heads": ["user_id", "correction_id", "current_version_id"],
        "app.individual_value_evidence": ["user_id", "individual_value_id", "source_position", "correction_id", "version_id"],
        "app.individual_value_feedback_links": ["user_id", "individual_value_id", "legacy_feedback_id_raw", "matched_feedback_id", "resolution_status"],
        "app.common_value_evidence": ["user_id", "common_value_id", "source_position", "correction_id", "version_id"],
        "app.common_value_heads": ["user_id", "common_value_id", "latest_feedback_id"],
        "app.news_articles": ["news_id", "url", "origin_raw_row_id"],
        "app.news_sessions": ["user_id", "session_id", "internal_session_id", "created_at_raw"],
        "app.news_session_heads": ["user_id", "session_id", "selection_event_id"],
        "app.news_selection_resolutions": ["user_id", "session_id", "event_count", "resolution_status"],
    }
    tables = []
    for table in sorted(set(empty_columns) | set(expected)):
        rows = expected.get(table, [])
        columns = list(rows[0]) if rows else empty_columns[table]
        tables.append({"table": table, "columns": columns, "rows": rows})
    raw = [{"raw_row_id": r["id"], "batch_id": manifest["snapshot_id"], "sheet_name": r["sheet"],
            "row_number": r["row_number"], "row_hash": digest(json_bytes(r["cells"])),
            "headers_sha256": digest(json.dumps(r["headers"], ensure_ascii=True).encode("utf-8")),
            "cells_sha256": digest(json.dumps(r["cells"], ensure_ascii=True).encode("utf-8"))}
           for r in raw_rows]
    return {"format_version": 1, "snapshot_id": manifest["snapshot_id"], "tables": tables,
            "source_files": manifest["files"], "raw_rows": raw,
            "sheet_tables": {n: "app." + TABLES[n] for n in COLUMNS},
            "note": "原文を含む照合期待値。Git登録・ログ出力禁止。"}


# バックアップの検査レポートとSQLをGit除外領域へ新規生成する関数
def prepare(directory, output):
    directory = Path(directory).resolve()
    manifest, sheets = load_backup(directory)
    report, raw_rows, valid, projections = inspect_sheets(manifest, sheets)
    output = protected_directory(output)
    output.mkdir(parents=True, exist_ok=False)
    (output / "report.json").write_bytes(json_bytes(report))
    schema = (ROOT / "migration_tools" / "001_supabase_schema.sql").read_bytes()
    (output / "001_supabase_schema.sql").write_bytes(schema)
    expected = {}
    sql = generate_sql(directory, manifest, raw_rows, valid, projections, report, expected).encode("utf-8")
    # エラーがあるSQLはレビュー対象に限定し、実行用の名前を与えない。
    needs_review = any(i["disposition"] == "requires_review" for i in report["issues"])
    sql_name = "load.REVIEW_REQUIRED.sql" if needs_review else "load.sql"
    (output / sql_name).write_bytes(sql)
    verification = build_verification(manifest, raw_rows, expected)
    (output / "verification.json").write_bytes(json_bytes(verification))
    artifact_manifest = {"snapshot_id": manifest["snapshot_id"], "source_directory": str(directory),
                         "apply_ready": not needs_review,
                         "target_approval_required": True,
                         "files": {n: digest((output / n).read_bytes())
                                   for n in ("report.json", "001_supabase_schema.sql", sql_name, "verification.json")}}
    (output / "artifacts.json").write_bytes(json_bytes(artifact_manifest))
    return report, artifact_manifest


# ローカル生成専用CLIを実行し個人情報を含む値や例外を表示しない関数
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report, artifacts = prepare(args.backup, args.output)
        print(json.dumps({"output_directory": str(args.output), "error_count": report["error_count"],
                          "issue_counts": report["issue_counts"], "apply_ready": artifacts["apply_ready"],
                          "counts": report["counts"]}, ensure_ascii=False))
        return 0 if artifacts["apply_ready"] else 2
    except Exception as exc:
        print("移行準備失敗: " + type(exc).__name__ + "（詳細値は表示しません）", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
