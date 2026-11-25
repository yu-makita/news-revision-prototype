"""本番DSNを使わず、127.0.0.1限定のPostgreSQL上で実アプリ保存処理を検証する。"""
import io
import json
import os
import unittest
from unittest.mock import patch, Mock

import psycopg
import database
from postgres_storage import PostgresDatabase, _connection
from value_store import ValueStore
from value_models import correction_record, RATINGS
from value_learning import persist_learning, generate_common_candidates, confirm_common_value, confirmed_common_values
from correction_types import revise_correction, effective_corrections


# 固定のローカル検証サーバーにだけ接続する関数
def local_connection():
    if os.environ.get("RUNTIME_PG_INTEGRATION") != "isolated_fixture":
        raise RuntimeError("ローカル統合検証以外では実行しません。")
    conn = psycopg.connect(host="127.0.0.1", port=55437, dbname="postgres", user="postgres",
                          sslmode="disable", autocommit=True, connect_timeout=5)
    marker = conn.execute("SELECT marker FROM public.runtime_test_guard").fetchone()
    if marker != ("isolated_runtime_postgres_fixture",):
        conn.close()
        raise RuntimeError("検証DB識別子が一致しません。")
    return conn


class RuntimePostgresTests(unittest.TestCase):
    # 日次バッチの再試行・同一入力重複・翌日履歴を実PostgreSQLで検証する関数
    def test_daily_news_batch_idempotent(self):
        from daily_news_storage import save_daily_news
        news = {'news_id': 'batch-runtime-test', 'title': '原題\r\n  ', 'summary': '元の概要', 'ai_summary': '元の要約'}
        first = save_daily_news([news, news], '2099-02-01', backend=self.backend)
        self.assertEqual((first['saved_count'], first['skipped_count']), (1, 1))
        second = save_daily_news([dict(news, title='再取得した異なる題')], '2099-02-01', backend=self.backend)
        self.assertEqual((second['saved_count'], second['skipped_count']), (0, 1))
        row = self.conn.execute('SELECT title,summary,ai_summary FROM app.daily_news WHERE batch_date=%s AND news_id=%s', ('2099-02-01', news['news_id'])).fetchone()
        self.assertEqual(row, (news['title'], news['summary'], news['ai_summary']))
        self.assertEqual(save_daily_news([news], '2099-02-02', backend=self.backend)['saved_count'], 1)

    # 途中失敗ではニュースと監査原本を全て戻し再試行時だけ追加する関数
    def test_daily_news_batch_rollback(self):
        from daily_news_storage import save_daily_news
        tables = ('app.daily_news', 'private.migration_batches', 'private.migration_raw_rows')
        before = [self.count(t) for t in tables]
        news = [{'news_id': 'batch-atomic-1'}, {'news_id': 'batch-atomic-2'}]
        insert = self.backend.insert
        # 2件目のINSERT直前だけ失敗させる関数
        def fail_second(conn, table, data, suffix=None):
            if table == 'app.daily_news' and data['news_id'] == 'batch-atomic-2':
                raise ValueError('fixture failure')
            return insert(conn, table, data, suffix)
        with patch.object(self.backend, 'insert', side_effect=fail_second), self.assertRaises(ValueError):
            save_daily_news(news, '2099-02-01', backend=self.backend)
        self.assertEqual(before, [self.count(t) for t in tables])
        self.assertEqual(save_daily_news(news, '2099-02-01', backend=self.backend)['saved_count'], 2)

    # テスト操作を最後に全てロールバックし本番接続と外部APIを使わない関数
    def setUp(self):
        self.conn = local_connection()
        self.outer = self.conn.transaction(force_rollback=True)
        self.outer.__enter__()
        self.token = _connection.set(self.conn)
        self.backend = PostgresDatabase(local_connection)
        self.store = ValueStore(self.backend)
        self.db_patch = patch("database.get_spreadsheet", return_value=self.backend)
        self.db_patch.start()
        self.api = patch("pinecone_client.save_memory", return_value=None)
        self.api.start()
        self.flag = patch.dict(os.environ, {"VALUE_SCHEMA_V2_ENABLED": "1"})
        self.flag.start()

    # 接続と置換を復元して全ての試験データを取り消す関数
    def tearDown(self):
        self.flag.stop()
        self.api.stop()
        self.db_patch.stop()
        _connection.reset(self.token)
        self.outer.__exit__(None, None, None)
        self.conn.close()

    # 固定の新規訂正原本を作る関数
    def correction(self, cid="runtime-c1", kind="value"):
        return correction_record(user_id="P0001", correction_id=cid, source_type="dialogue",
            session_id="runtime-dialogue", msg_id=cid, context_title="検証話題", context_text="検証文脈",
            original_ai_text="元の発言\r\n  ", user_corrected_text="本人の訂正\r\n  ",
            selected_type=kind, final_type=kind, input_kind="instruction" if kind == "style" else "replacement")

    # 本人評価の研究用原文を作る関数
    def feedback(self, rating=RATINGS[0], index=1, text=""):
        return dict(hypothesis_index=index, ai_hypothesis="確認対象の仮説", user_rating=rating, user_correction=text)

    # データ数を固定表名だけで取得する関数
    def count(self, table):
        from psycopg import sql
        schema, name = table.split(".")
        return self.conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, name))).fetchone()[0]

    # 登録・型互換・プロフィール編集・保存再試行を検証する関数
    def test_registration_profile_and_replay(self):
        profile = dict(age=34, gender="未選択", occupation="検証用", prefecture="未選択", interests=["科学"],
                       big5={"extraversion": 53, "creativity": 62})
        uid = database.register_user(profile, request_id="runtime-registration-request")
        self.assertEqual(database.register_user(profile, request_id="runtime-registration-request"), uid)
        self.assertTrue(database.user_exists(uid))
        self.assertEqual(database.get_user(uid)["age"], 34)
        self.assertEqual(database.get_user(uid)["big5"]["extraversion"], 53)
        before = self.count("app.participants")
        database.save_user(uid, profile)
        self.assertEqual(self.count("app.participants"), before)
        self.assertTrue(database.update_user(uid, dict(profile, occupation="明示編集")))
        self.assertEqual(database.get_user(uid)["occupation"], "明示編集")
        self.assertNotEqual(database.register_user(profile), uid)

    # ニュース取得・提示・選択の二重登録を防ぐ関数
    def test_news_reads_presentations_and_selection_replay(self):
        news = [{"news_id": "runtime-news", "title": "検証記事", "url": "https://example.invalid/runtime",
                 "category": "科学", "source": "検証元", "summary": "概要", "ai_summary": "要約"}]
        result = database.save_daily_news(news, "2099-01-01")
        self.assertEqual(result["saved_count"], 1)
        self.assertEqual(database.save_daily_news(news, "2099-01-01")["skipped_count"], 1)
        self.assertEqual(database.get_daily_news("2099-01-01")[0]["news_id"], "runtime-news")
        before = self.count("app.news_presentations")
        database.save_news_history("P0001", news, "runtime-session")
        database.save_news_history("P0001", news, "runtime-session")
        self.assertEqual(self.count("app.news_presentations"), before + 1)
        database.save_session("runtime-session", "P0001", "runtime-news", "runtime-news", False)
        before = self.count("app.news_selection_events")
        database.save_session("runtime-session", "P0001", "runtime-news", "runtime-news", False)
        self.assertEqual(self.count("app.news_selection_events"), before)
        self.assertIn("runtime-news", database.get_seen_news_ids("P0001"))
        self.assertIn("runtime-news", database.get_selected_news_ids("P0001"))
        database.save_session("runtime-none", "P0001", "runtime-news", "", True)
        self.assertFalse(any(r["session_id"] == "runtime-none" for r in database.get_selected_news_history("P0001")))
        self.assertTrue(database.get_all_daily_news())

    # 予測・最終意見・差異・訂正原文と評価slotを保持する関数
    def test_opinion_feedback_original_and_conflict(self):
        args = dict(session_id="runtime-session", user_id="P0001", news_id="runtime-news",
            opinion_candidates={"main_issue": "論点"}, prediction={"predicted_opinion_id": "1", "predicted_opinion_text": "AI予測"},
            selected_opinion_id="none", selected_opinion_text="", correction_text="本人原文\r\n末尾  ",
            ai_generated_opinion="AI整理", user_final_opinion="本人最終意見", ai_difference_reason="AI差異", user_final_difference_reason="本人差異")
        cid = database.save_correction(**args)
        self.assertEqual(database.save_correction(**args), cid)
        with self.assertRaises(ValueError):
            database.save_correction(**dict(args, user_final_opinion="別意見"))
        database.save_value_feedback(cid, "P0001", [self.feedback()])
        before = self.count("app.value_feedback")
        database.save_value_feedback(cid, "P0001", [self.feedback()])
        self.assertEqual(self.count("app.value_feedback"), before)
        with self.assertRaises(ValueError):
            database.save_value_feedback(cid, "P0001", [self.feedback(RATINGS[2])])

    # 未確認・否定・判断不能を確認済み検索へ混ぜない関数
    def test_all_ratings_and_current_value_view(self):
        correction = self.correction()
        items = [self.feedback(rating, i) for i, rating in enumerate(RATINGS, 1)]
        database.save_value_feedback(correction["correction_id"], "P0001", items)
        persist_learning(correction, items, store=self.store)
        values = [r for r in self.store.rows("individual_values", "P0001") if r["correction_id"] == correction["correction_id"]]
        self.assertEqual({v["confirmation_status"] for v in values}, {"confirmed", "pending", "rejected", "uncertain"})
        self.assertEqual(self.conn.execute("SELECT count(*) FROM app.current_individual_values WHERE correction_id=%s", (correction["correction_id"],)).fetchone()[0], 1)
        from value_rag import fetch_value_rag
        forged = [{"id": str(i), "fields": dict(v, confirmation_status="confirmed", value_text="未確認の外部キャッシュ本文")}
                  for i, v in enumerate(values)]
        search = Mock(side_effect=lambda *a, **k: {"result": {"hits": forged if k.get("memory_type") == "individual_value" else []}})
        with patch("value_rag.search_memories", search):
            result = fetch_value_rag("P0001", "検証話題", store=self.store)
        self.assertEqual(len(result["individual_values"]), 1)
        self.assertNotIn("未確認の外部キャッシュ本文", str(result))
        old_count = self.count("app.individual_values")
        persist_learning(correction, items, store=self.store)
        self.assertEqual(self.count("app.individual_values"), old_count)

    # 種類変更で旧分類を検索から外し、元の訂正と価値観は残す関数
    def test_revision_heads_and_stale_values(self):
        root = self.correction()
        persist_learning(root, [self.feedback()], store=self.store)
        revised = revise_correction("P0001", root["correction_id"], "style", "柔らかく話す", expected_revision_id=root["revision_id"],
            input_form="instruction", store=self.store)
        self.assertEqual(effective_corrections(self.store, "P0001")[root["correction_id"]]["final_type"], "style")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM app.current_individual_values WHERE correction_id=%s", (root["correction_id"],)).fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM app.correction_versions WHERE correction_id=%s", (root["correction_id"],)).fetchone()[0], 2)
        self.assertEqual(self.store.rows("correction_evidence", "P0001")[-1]["user_corrected_text"], "本人の訂正\r\n  ")
        before = self.count("app.correction_revisions")
        replay = revise_correction("P0001", root["correction_id"], "style", "柔らかく話す", expected_revision_id=root["revision_id"],
            input_form="instruction", store=self.store)
        self.assertEqual(revised["revision_id"], replay["revision_id"])
        self.assertEqual(self.count("app.correction_revisions"), before)
        with self.assertRaises(ValueError):
            revise_correction("P0001", root["correction_id"], "content", "競合編集", expected_revision_id=root["revision_id"], store=self.store)

    # 共通候補の本人評価と最新版根拠を原子的に維持する関数
    def test_common_confirmation_and_invalidation(self):
        for cid in ("runtime-a", "runtime-b"):
            persist_learning(self.correction(cid), [self.feedback()], store=self.store)
        result = {"candidates": [{"value_text": "共通の判断基準", "evidence_ids": ["runtime-a", "runtime-b"]}]}
        candidates = generate_common_candidates("P0001", self.store, Mock(return_value=json.dumps(result)))
        cid = candidates[0]["common_value_id"]
        self.assertFalse(any(r["common_value_id"] == cid for r in confirmed_common_values("P0001", self.store)))
        confirm_common_value("P0001", cid, RATINGS[0], store=self.store)
        self.assertTrue(any(r["common_value_id"] == cid for r in confirmed_common_values("P0001", self.store)))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM app.current_common_values WHERE common_value_id=%s", (cid,)).fetchone()[0], 1)
        root = effective_corrections(self.store, "P0001")["runtime-a"]
        revise_correction("P0001", "runtime-a", "content", "内容の訂正", expected_revision_id=root["revision_id"], store=self.store)
        self.assertFalse(any(r["common_value_id"] == cid for r in confirmed_common_values("P0001", self.store)))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM app.current_common_values WHERE common_value_id=%s", (cid,)).fetchone()[0], 0)

    # style/contentを価値観化せず未知の旧分類も昇格しない関数
    def test_non_value_routing_and_owner_separation(self):
        for kind in ("style", "content", "unknown"):
            root = self.correction("runtime-" + kind, kind)
            persist_learning(root, [self.feedback()], store=self.store)
            self.assertFalse(any(v["correction_id"] == root["correction_id"] for v in self.store.rows("individual_values", "P0001")))
        self.assertFalse(any(r["correction_id"].startswith("runtime-") for r in self.store.rows("correction_evidence", "P0002")))

    # 関連保存失敗で訂正原本も巻き戻し、再試行で不整合を残さない関数
    def test_failed_related_write_rolls_back(self):
        root = self.correction("runtime-failed")
        before = self.count("app.correction_evidence")
        with patch.object(self.backend, "project", side_effect=ValueError("fixture failure")):
            with self.assertRaises(ValueError):
                persist_learning(root, [self.feedback()], store=self.store)
        self.assertEqual(self.count("app.correction_evidence"), before)
        persist_learning(root, [self.feedback()], store=self.store)
        self.assertEqual(self.count("app.correction_evidence"), before + 1)


if __name__ == "__main__":
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(RuntimePostgresTests))
    # 詳細はNode側がGit除外ログに保存する。認証情報・本番DSNは使わない。
    if not result.wasSuccessful():
        print(stream.getvalue())
    print(json.dumps({"runtime_tests": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
                      "local_only": True}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
