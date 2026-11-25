# Gemini Embedding 実装

## 構成と切替境界

新規のEmbedding投影は既存 `google-genai` SDKの `gemini-embedding-001`、1024次元を使用する。保存文は `RETRIEVAL_DOCUMENT`、検索文は `RETRIEVAL_QUERY`。E5のprefixは付けない。応答の件数、次元、有限値、非ゼロを検証し、手動でL2正規化してfloat32で保存する。GroqのLLM処理は変更しない。

モデル・次元・task・正規化方式から別 `profile_id` を生成する。検索はDBで有効化されたprofileのみを使用する。Geminiの版を投入するだけでは現在版ポインターも検索profileも変更しない。承認後のactivateで全件照合・現在版の競合・全記憶のカバレッジを検証し、同一トランザクションで切り替える。旧E5版、Pinecone原本、訂正履歴、本人確認状態は保持する。既存のユーザー条件とSQLの現在版・本人確認済み価値観の検索条件は維持する。

現在の設定を維持するため、既存の有効E5 profileは切替まで遅延ロードの互換経路を使う。アプリ起動時やGemini経路ではPyTorch・sentence-transformersをロードしない。`RAG_BACKEND`や本番profileは今回変更していない。

## キャッシュ・計測・失敗

キャッシュはprofile・本人ID・task・原文hashを含むキーで分離する。保存時は同じ本人・同じprofile・同じ原文の既存DBベクトルも再利用する。メモリー内キャッシュは最大512件。移行の `--cache-path` はGit除外済みディレクトリ内の `*.embedding-cache.json` のみを許可し、原文・本人ID・秘密値を記載しない。ただしベクトル自体を含むためバックアップ同様に管理する。

`GeminiEmbedder.stats()` および準備結果の `embedding_metrics` は `api_calls`（呼出試行数）、`api_seconds`、`encode_seconds`、`cache_hits`、`database_reuses`、`errors` を返す。SDKは30秒のタイムアウト、attempts=1。失敗時は原文やSDK例外本文を表示せず停止する。自動再試行はない。再実行時は正常なキャッシュだけを利用する。

APIキーはサーバー側の `GEMINI_API_KEY`（または `GOOGLE_API_KEY`）で設定する。コード・Gitには含めない。追加依存は `migration_tools/requirements-vector.txt` を参照。

## 将来の承認後に使う移行手順（今回は未実行）

1. 全writerを停止し、既存pgvectorの現在版を読み取り専用で退避する。
   `python -m migration_tools.vector_migration export-pg --output local_backups/pgvector_before_gemini`
2. 退避件数・ID・原文・メタデータと対象66件を照合する。増加していれば追加分も含める。既存Pineconeバックアップをsourceに使うこともできるが、現在のPG記憶が含まれなければ切替を拒否する。
3. 原文のGemini送信を別途承認した後にローカル投影を準備する。
   `python -m migration_tools.vector_migration prepare --source local_backups/pgvector_before_gemini --output local_backups/gemini_prepared --approve-embedding-api --cache-path local_backups/gemini.embedding-cache.json`
4. `preflight --directory local_backups/gemini_prepared --output local_backups/gemini_preflight.json` で接続先・内容を確認する。既存pgvector表を再作成するDDLは不要。
5. 本番書込の明示承認後、既存CLIの `import` を `--directory`、`--approve-write`、`--plan`、`--confirm-target` 付きで実行する。この時点では別profileの版と原本コピーのみ追加する。
6. `verify` で原本の全ID・ユーザー・種別・次元・メタデータ・ベクトルとGemini投影を照合する。E5とGeminiの成分一致を要求するのではなく、原本保持と新投影の各ハッシュを別々に照合する。
7. 実検索を確認して切替承認後、全writer停止と `RAG_WRITES_FROZEN=1` を設定し、`activate` を同じ承認引数と `--confirm-writers-paused` 付きで実行する。PG退避をsourceとした場合Pineconeへの接続は不要。切替後はfreezeを解除する。既存RAGバックエンドの切替は別途承認対象。

本実装時にはGeminiへの実データ送信、本番DDL・投入・activateを実行していない。既存66件のバックアップも変更していない。

仕様参照: [Gemini Embeddings](https://ai.google.dev/gemini-api/docs/embeddings)、[google-genai SDK](https://googleapis.github.io/python-genai/)。
