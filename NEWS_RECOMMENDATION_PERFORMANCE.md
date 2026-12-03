# ニュース推薦の遅延調査と通信待ちの削減

## 実行経路

`pages/home_page.py` のニュース取得・推薦ボタン → 保存済み記事取得 → 選択済みID取得 → カテゴリ別候補抽出 →
`recommend_from_saved_news()` → `retrieve_recommendation_memories()`（EmbeddingとRAG）→ Groq推薦 →
`save_news_history()` → `PostgresTable.append_rows()` → 記事ごとの `PostgresDatabase.append()`。

ユーザーモードは9記事で `db.append` 9回、開発者モードは10記事で10回。記事の選択確定時の `save_session()` は別の操作で、この推薦ボタン内には含まない。

各appendは以下を保存する。

- `app.news_presentations`：参加者ID、ニュースID、共通の提示日時、セッションID、タイトル、カテゴリ、配信元、URL。
- `private.migration_batches` と `private.migration_raw_rows`：各記事1件ずつの監査情報。原文セル、列定義、ハッシュ、原本IDなど。
- `app.news_articles` と `app.news_sessions`：関連付け用の情報。既存ならON CONFLICTで追加しない。1セッションに提示が9件あってもセッション自体は1件。

既存キー（参加者ID・セッションID・ニュースID）の同一内容再試行は追加しない。新しい推薦セッションを作ると別の提示記録になるのは既存の研究仕様。

## 確認できた原因

保存全体は `@database_write`、`append_rows`、各appendの入れ子で、外側のDB接続とトランザクションを再利用する。
記事ごとの物理接続やCOMMITを9回繰り返しているわけではない。
ただし入れ子のSAVEPOINT/RELEASE、ロック取得SQL、重複照合、監査INSERT2件、序数取得、提示INSERT、関連情報INSERT2件を、従来は逐次送信して待っていた。
記事ごとの監査生成・提示・投影部分だけでも6文あるため、小さいSQLの通信待ちが繰り返される構造になっている。

提供された約19.94秒の計測そのものの完全なトレースは、手元の保存ログには見つからなかった。数値を別実行と混ぜて内訳を断定していない。
既存 `local_backups/performance_after_pool.log` の別の推薦実行では次を確認した。

| 項目 | 実測 |
| --- | --- |
| 推薦操作全体 | 11.323秒 |
| db.append | 10回、合計3.505秒、各0.274〜0.544秒 |
| RAG全体 | 5.096秒 |
| Gemini API | 2.174秒（RAG内） |
| Groq API | 1.285秒 |
| 接続利用 | 新規0、プール取得6、Context再利用11 |
| 書込ロック待ちの計測 | 12回、合計0.366秒（append内の分を含む） |

このログのAPI外の排他的時間には、`embedding.generate` 2.595秒、`llm.groq` 0.618秒、DB読取0.420秒などもある。
Embedding経路にはSDK import、設定・クライアント生成、キャッシュロック、応答検証・正規化があり、Groq経路にもクライアント生成等がある。
既存ログではそれらの内部処理別の時間までは分離されていないため、どれか一つが原因だとは断定しない。
親処理に子処理の時間が含まれるので、RAGとGemini、appendと内部ロックの時間は単純に加算しない。

## 実装した変更

`postgres_storage.py` の `news_history` 新規行にだけ `conn.pipeline()` を適用した。
SQL・パラメーター・実行順序・保存行数・重複チェック・監査原本は変えず、送受信の待ちをまとめる。
既存の接続、トランザクション、SAVEPOINT、ロック、ワーカーフェンスはそのまま。
他の表は従来の同期経路を使い、推薦・RAG・対話・実験・管理画面のロジックは変更していない。

序数のfetchoneで必要な結果を取得し、pipeline終了でエラーを検出してからappendを戻す。
失敗時は従来と同じ外側トランザクションで全件ロールバックする。
`performance_metrics.py` は無変更。正常時のログ操作名別件数とJSONフィールド集合が旧経路と一致することも検証した。

Psycopgの説明：<https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html>。
既存requirementsの `psycopg[binary]==3.3.9`、ローカルlibpq 18.4で対応を確認。

## 変更前後の測定と限界

隔離localhost PGlite、記事9件、ウォームアップ後3回の中央値。比較元はpipelineだけを無効化した旧通信経路で、保存処理そのものは共通。
DB内のnow()・UUID・提示日時を固定した別の比較では、監査と関連表を含め保存内容が完全一致した。

| 同期の旧通信経路 | pipeline適用 |
| --- | --- |
| 0.073519秒 | 0.086434秒 |

この条件では速くなっていない。外部ネットワーク遅延がないローカルDBなので、実環境の短縮秒数・倍率をこの測定から推測しない。
Streamlit Cloud→Supabaseでの適用後実測は未実施であり、実環境での速度改善は未確認。
継続確認は同条件で9記事の推薦を行い、既存ログのaction全体・append合計・接続利用を比較する。新しいログ出力は追加していない。

## 検証

- 比較・障害・タイミング統合テスト3件。
- 既存PostgreSQL保存統合テスト10件。
- 接続プール8件、性能ログ10件、ニュース候補2件。
- 途中のSQLエラーで全表ロールバック、再試行時全9記事保存、同一再試行の重複なし、内容不一致時拒否を確認。
- 既存データ照合28項目は不変。本番DBへの書込・スキーマ変更・GitHubへのpushはしていない。

変更ファイル：`postgres_storage.py`、`migration_tools/integration/news_performance_tests.py`、
`migration_tools/integration/runtime_server.mjs`、この説明書。
