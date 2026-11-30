# 処理時間・操作別待ち時間の計測

DB接続効率化により、新規接続・プール再取得・操作内再利用を `db_connection_counts` で区別するように拡張した。従来の `db.connect` も保持する。詳細は [DB_CONNECTION_POOLING.md](DB_CONNECTION_POOLING.md) を参照。

## 計測する範囲

`performance_metrics.py` の `Span` / `timed()` は `time.perf_counter()` を使用する。既存のGroq・Embedding・対話生成の計測値と戻り値は維持し、処理の順序・内容・APIパラメーター・保存データは変更しない。追加のAPI呼出、DB書込、プロファイルの切替はない。

Streamlitでは、ボタン押下後の処理ブロックに `user_action()` を追加した。単なる描画は `ui.*` のprocessであり、ユーザー操作と区別する。

| 操作名 | 合計に含む処理 |
| --- | --- |
| `news.recommend` | 保存済みニュースと既読履歴のDB読取、候補選択、RAG、Groq推薦、提示履歴保存、再描画要求まで |
| `news.select` | 選択イベントの保存、Embedding・RAG登録、画面遷移まで |
| `opinions.generate_predict` | 意見候補10件の生成、本人らしい意見と価値観仮説の予測 |
| `opinions.confirm_review` | 意見選択と自由記述から本人確認用の文章・予測との差異を生成 |
| `correction.save` | ニュースの訂正・評価・個別価値観のDB保存、Embedding、RAG同期、完了状態更新 |
| `correction.edit_save` | 保存済み訂正の再編集、履歴追加、現在版変更、検索同期 |
| `dialogue.start` | 対話状態の初期化、両者のDB・RAG情報取得、ペルソナ準備 |
| `dialogue.first_turn` / `dialogue.continue` | 必要なペルソナ更新、1発言の生成、対話履歴・次の話者の状態更新 |
| `dialogue.correct` | 発言の訂正を対話中の状態に反映。永続保存は従来通り終了時 |
| `dialogue.end_request` | 終了ボタンの処理と分析画面への遷移要求 |
| `dialogue.end_analysis` | 終了後の訂正・個別価値観の分析。分析結果が未取得の場合だけ計測 |
| `dialogue.end_save` | 本人評価後の保存、Embedding・RAG同期、対話状態の終了処理 |
| `values.common.extract` / `values.common.confirm` | 共通価値観候補の抽出・保存、本人評価の保存 |
| `rag.retry_sync` | 本人が指定した検索同期の再試行 |

「対話終了」は、再描画前の終了要求、分析、本人が評価を入力した後の保存という実際の待機区間を別操作として記録する。本人が評価を考えて入力している時間を待ち時間へ加算しない。再描画をまたぐブラウザーの転送・描画時間やクリック前のネットワーク時間は計測範囲外。合計は各操作ブロックのサーバー処理時間であり、ブラウザー上の体感時間の完全な計測ではない。

## 内部処理

ニュース取得・記事取得は `news.fetch*` / `news.article_fetch`、DB読取は `db.*read*`、RAGは `rag.retrieve` / `news.recommend_rag`、推薦推論は `news.recommend_inference`、10候補は `opinions.generate_ten`、意見予測は `opinions.predict`、発言生成は `dialogue.generate_turn` で区別する。

訂正DB保存は `correction.db_save`、個別価値観の処理は `values.individual.*`、共通価値観は `values.common.*`、Embedding生成は `embedding.generate`、pgvector登録・検索・同期は `pgvector.*` / `rag.sync`。pgvectorのSQL類似検索 `pgvector.similarity_sql`、Embedding後の書込 `pgvector.persist`、DB書込ロック待機 `db.write_lock_wait` も分離する。

ニュースの意見予測と価値観仮説が同じLLMリクエストで生成される箇所は、その合同処理の時間を記録する。価値観だけの推論時間を推測で分割しない。個別価値観の保存と共通価値観の保存は別の内部spanで確認できる。

## ログ形式と呼出回数

標準エラーの `news_revision.performance` loggerへJSONを1spanにつき1行出力する。既存の通常ログと区別するため `event="performance"`, `version=1` を付ける。

- `operation`, `kind`（action / process / api）、`status`（success / failure / interrupted）。通常のStreamlitのRerunExceptionは画面遷移として成功のまま扱う。
- ランダムな `trace_id`, `span_id`, `parent_span_id`, `action_id`, `action_name`。実ユーザーID・ニュースID・対話セッションIDは使用しない。
- `elapsed_seconds` は子処理を含む時間、`exclusive_seconds` は直接の子span時間を引いた時間。
- `api_call_count` / `api_counts` はそのspan配下のSDK・HTTPの呼出試行数。`groq`, `gemini_embedding`, `gemini_llm`, `news_http` ごとに集計し、失敗した呼出も数える。キャッシュ再利用だけの場合は0回。
- `api_elapsed_seconds` は配下のSDK・HTTP呼出実時間。プロバイダーのキュー・推論・通信などを含む観測時間。
- GroqのAPI spanには、応答usageが提供する `queue_seconds`, `prompt_seconds`, `inference_seconds`（completion_time）, `server_total_seconds` を追加する。値が取得できないGeminiなどはnull。API実時間との差を「通信時間」や「待機時間」と断定しない。
- `failed_descendants` は子孫の失敗数。親処理がフォールバックなどで成功しても、内部の失敗は残す。UIで捕捉・表示した保存や生成の失敗は操作spanにも反映する。

回数はSDKを呼び出した回数であり、SDK内部で隠れて行われるリトライやHTTPリダイレクトの実リクエスト数までは取得しない。既存SDKの再試行設定は変更していない。DBアクセスは外部推論API回数には含めず、内部spanとして計測する。

階層の全 `elapsed_seconds` や `api_call_count` を単純に足すと重複する。操作の合計にはaction行の値を使用し、内訳の加算には同一操作内の `exclusive_seconds` を使う。APIサーバーの推論・待機時間はAPI実時間に含まれるため、別枠で解釈する。

ログに関数引数・戻り値・例外本文・プロンプト・本人の発言・訂正原文・キー・接続文字列は渡さない。既存の対話生成debug出力から発言全文のreprも除去した。計測ログの出力例外は本処理へ伝播しない。`PERFORMANCE_LOG_ENABLED=0` で計測ログの出力だけを停止できる。

## 操作別の集計

必要な場合は実行ログをGit除外済みの `local_backups/` などへ保管する。通常ログを混ぜたファイルでも、以下のコマンドは計測JSON行だけを読む。

```text
python performance_report.py local_backups/performance.log
```

標準入力からも読み取れる。出力は操作ごとの合計、API回数・時間、排他的な処理別時間、直下の子処理、取得済みプロバイダー時間とその対象API件数。未完了のactionは完了レポートとして出さない。機密情報を含む可能性のある通常ログ行は再出力しない。画面に計測情報を追加したり、計測専用のDB表を作ったりする処理はない。

## 検証

追加テストでは階層・API回数の二重加算防止、操作合計と排他的内訳、並行スレッドの分離、API失敗・捕捉済み同期失敗、Geminiキャッシュ時0回、Groq提供時間、未取得時間のnull、機密情報の除外、Streamlit再描画、ログ障害時の動作維持を確認する。既存テストと、一時ローカルPostgreSQLで保存・ロールバック・pgvector検索・現在版制約を再検証する。本番API・本番DB・Actionsを実行するテストは含めない。
