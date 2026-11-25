"""読み取り調査・dry-run・明示apply。インポートだけでは接続しない。"""
import argparse
import json
import re
from value_models import correction_record, individual_from_feedback, feedback_id, now_iso
from value_store import ValueStore, setup_value_sheets, HEADERS


# 任意の旧シートを変更せず読み取る関数
def read_optional_sheet(spreadsheet, name):
    from gspread.exceptions import WorksheetNotFound
    try:
        return spreadsheet.worksheet(name).get_all_records()
    except WorksheetNotFound:
        return []


# 旧レコードの明示された文章区画だけを取得する関数
def text_section(text, heading):
    match = re.search(re.escape(heading) + r"\s*(.*?)(?=\n【|$)", text, re.S)
    return match.group(1).strip() if match else ""


# 新旧の原本を読み取り専用で移行計画へ変換する関数
def plan_migration(user_id, corrections, feedback, pinecone_records, news_records=()):
    evidence = {}
    values = {}
    errors = []
    news_map = {str(r.get("news_id")): r for r in news_records}
    for row in corrections:
        if row.get("user_id") != user_id:
            continue
        cid = str(row.get("correction_id", ""))
        if not cid:
            errors.append({"id": "correction-without-id", "reason": "訂正IDがありません。"})
            continue
        news = news_map.get(str(row.get("news_id")), {})
        raw = str(row.get("user_correction", row.get("correction_text", "")))
        # 既存correctionsの実際の見出しに対応し、不明な列を推測しない。
        raw = str(row.get("user_correction_text", raw))
        evidence[cid] = correction_record(user_id=user_id, correction_id=cid, source_type="news",
            session_id=str(row.get("session_id", "")), news_id=str(row.get("news_id", "")),
            context_title=str(news.get("title", "")), context_text=str(news.get("ai_summary") or news.get("summary", "")),
            original_ai_text=str(row.get("ai_predicted_opinion", "")), user_corrected_text=raw,
            user_reason="", ai_difference_reason=str(row.get("ai_difference_reason", "")),
            user_final_difference_reason=str(row.get("user_final_difference_reason", "")),
            user_final_opinion=str(row.get("user_final_opinion", "")),
            selected_opinion_id=str(row.get("user_selected_index", "")),
            selected_opinion_text=str(row.get("user_selected_opinion", "")),
            has_user_correction=bool(raw.strip()), prediction_matched=row.get("prediction_matched", ""),
            created_at=str(row.get("created_at") or ""))
        # 元データに時刻がなければ不明として保持する。
        evidence[cid]["created_at"] = str(row.get("created_at") or "")
        evidence[cid]["updated_at"] = evidence[cid]["created_at"]
    legacy_feedback = []
    for item in pinecone_records:
        rid = str(item.get("id", ""))
        fields = item.get("fields", {})
        if fields.get("user_id", user_id) != user_id:
            errors.append({"id": rid, "reason": "Namespaceと所有者が不一致です。"})
            continue
        kind = fields.get("memory_type")
        if str(fields.get("schema_version")) == "2":
            continue
        text = str(fields.get("text", ""))
        if kind in ("correction", "dialogue_correction"):
            cid = str(fields.get("correction_id") or (rid[len("correction-"):] if rid.startswith("correction-") else rid))
            if cid in evidence:
                if not evidence[cid]["context_title"]:
                    evidence[cid]["context_title"] = str(fields.get("context_title", "")) or text_section(text, "【記事の話題】")
                if not evidence[cid]["context_text"]:
                    evidence[cid]["context_text"] = text_section(text, "【記事の詳細要約】")
                continue
            original = str(fields.get("original_ai_text") or fields.get("original_text") or text_section(text, "【AIが生成した元の発言】"))
            corrected = str(fields.get("user_corrected_text") or fields.get("corrected_text") or text_section(text, "【本人が訂正した発言】"))
            if not corrected:
                errors.append({"id": rid, "reason": "本人の訂正原文を特定できません。元データは保持します。"})
                continue
            evidence[cid] = correction_record(user_id=user_id, correction_id=cid,
                source_type="dialogue" if kind == "dialogue_correction" else "news",
                session_id=str(fields.get("session_id", "")), news_id=str(fields.get("news_id", "")),
                msg_id=str(fields.get("msg_id", "")), context_title=str(fields.get("topic") or fields.get("context_title") or text_section(text, "【対話テーマ】")),
                context_text=text, original_ai_text=original, user_corrected_text=corrected, user_reason=str(fields.get("user_reason", "")),
                has_user_correction=True, created_at=str(fields.get("created_at", "")))
            evidence[cid]["created_at"] = str(fields.get("created_at", ""))
            evidence[cid]["updated_at"] = evidence[cid]["created_at"]
        elif kind == "value_feedback":
            cid = str(fields.get("correction_id", ""))
            hypothesis = str(fields.get("ai_hypothesis", ""))
            if not hypothesis:
                match = re.search(r"AIの仮説：(.*?)\n本人の評価：", text, re.S)
                hypothesis = match.group(1) if match else ""
            rating = fields.get("user_rating", "")
            if not rating:
                match = re.search(r"本人の評価：([^\n]+)", text)
                rating = match.group(1) if match else ""
            added = fields.get("feedback_source") == "user_added"
            user_text = str(fields.get("user_correction") or (fields.get("user_confirmed_value", "") if added else text_section(text, "【本人による訂正・補足】")))
            if added and not user_text:
                user_text = text_section(text, "【本人が自発的に追加した価値観・判断傾向】")
            index = 0 if added else fields.get("hypothesis_index")
            if not cid or index is None:
                errors.append({"id": rid, "reason": "価値観の訂正IDまたは仮説番号が不明です。"})
                continue
            legacy_feedback.append(dict(user_id=user_id, correction_id=cid, hypothesis_index=index,
                ai_hypothesis=hypothesis, user_rating=rating, user_correction=user_text,
                feedback_id=feedback_id(user_id, cid, index), created_at=str(fields.get("created_at", ""))))
    # Sheetsの原本を優先し、同じフィードバックを二重に移行しない。
    by_slot = {}
    for row in legacy_feedback + [r for r in feedback if r.get("user_id") == user_id]:
        slot = (str(row.get("correction_id", "")), str(row.get("hypothesis_index", "")))
        by_slot[slot] = row
    # 同じ評価が旧PineconeとSheetsで別IDでも、元の訂正・仮説番号で一つにまとめる。
    for row in by_slot.values():
        cid = str(row.get("correction_id", ""))
        fid = row.get("feedback_id") or feedback_id(user_id, cid, row.get("hypothesis_index", ""))
        if cid not in evidence:
            errors.append({"id": fid, "reason": f"対応する訂正原本を特定できません: {cid}"})
            continue
        try:
            normalized = dict(row, feedback_id=fid)
            value = individual_from_feedback(normalized, evidence[cid])
            value["created_at"] = str(row.get("created_at") or evidence[cid].get("created_at") or "")
            value["updated_at"] = value["created_at"]
            values[value["individual_value_id"]] = value
        except Exception as exc:
            errors.append({"id": fid, "reason": str(exc)})
    return {"corrections": list(evidence.values()), "individual_values": list(values.values()), "unresolved": errors}


# 移行計画をdry-runまたは明示applyで処理する関数
def run_migration(plan, user_id, store=None, apply=False, save_fn=None, sync=True):
    report = {"mode": "apply" if apply else "dry-run", "planned": len(plan["corrections"]) + len(plan["individual_values"]),
              "migrated": 0, "skipped": 0, "failed": len(plan["unresolved"]), "errors": list(plan["unresolved"])}
    if not apply:
        report["changes"] = {"correction_ids": [r["correction_id"] for r in plan["corrections"]],
            "individual_value_ids": [r["individual_value_id"] for r in plan["individual_values"]]}
        return report
    store = store or ValueStore()
    for name, rows in (("correction_evidence", plan["corrections"]), ("individual_values", plan["individual_values"])):
        key = HEADERS[name][0]
        existing = {r[key] for r in store.rows(name, user_id)}
        for row in rows:
            try:
                if row["user_id"] != user_id:
                    raise ValueError("移行対象ユーザーが一致しません。")
                store.stage(name, row)
                report["skipped" if row[key] in existing else "migrated"] += 1
                existing.add(row[key])
            except Exception as exc:
                report["failed"] += 1
                report["errors"].append({"id": row[key], "reason": str(exc)})
    report["sync"] = store.sync(user_id, save_fn=save_fn) if sync else {"synced": 0, "skipped": 0, "failed": 0, "errors": [], "deferred": True}
    report["failed"] += report["sync"]["failed"]
    report["errors"].extend(report["sync"]["errors"])
    return report


# セットアップ・調査・移行・再同期を明示コマンドとして実行する関数
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "audit", "migrate", "sync"))
    parser.add_argument("--user-id")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--sheets-only", action="store_true")
    parser.add_argument("--generate-common", action="store_true")
    parser.add_argument("--report", help="調査結果と失敗IDの保存先JSON")
    args = parser.parse_args()
    from database import get_spreadsheet
    spreadsheet = get_spreadsheet()
    if args.action == "setup":
        result = setup_value_sheets(spreadsheet, apply=args.apply)
    else:
        if not args.user_id:
            parser.error("--user-id が必要です。")
        store = ValueStore(spreadsheet)
        if args.action == "sync":
            result = store.sync(args.user_id) if args.apply else {"mode": "dry-run", "pending": {
                name: [r[HEADERS[name][0]] for r in store.rows(name, args.user_id) if r.get("pinecone_sync_status") in ("pending", "failed")]
                for name in ("correction_evidence", "correction_revisions", "individual_values")}}
        else:
            records, configuration = [], None
            if not args.sheets_only:
                from pinecone_client import iter_memory_records, inspect_index_configuration, validate_integrated_index_configuration
                configuration = inspect_index_configuration()
                if args.apply and args.action == "migrate":
                    validate_integrated_index_configuration(configuration)
                records = list(iter_memory_records(args.user_id))
            plan = plan_migration(args.user_id, read_optional_sheet(spreadsheet, "corrections"),
                read_optional_sheet(spreadsheet, "value_feedback"), records,
                read_optional_sheet(spreadsheet, "daily_news"))
            result = run_migration(plan, args.user_id, store, apply=args.apply and args.action == "migrate", sync=not args.sheets_only)
            result["index_configuration"] = configuration
            if args.generate_common and args.apply and args.action == "migrate":
                from value_learning import generate_common_candidates
                result["common_candidates"] = generate_common_candidates(args.user_id, store)
    output = json.dumps(result, ensure_ascii=False, indent=2)
    print(output)
    if args.report:
        from pathlib import Path
        Path(args.report).write_text(output, encoding="utf-8")


if __name__ == "__main__":
    main()
