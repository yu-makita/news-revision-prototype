# 日次ニュースバッチのPostgreSQL保存

## 変更範囲

`.github/workflows/daily_news.yml` は従来と同じ毎日21:00 UTC（翌朝6:00 JST）と手動実行を維持する。Yahoo!ニュースの9カテゴリ・各最大5件、カテゴリごとの本文取得、一括要約、要約失敗時のRSS概要へのフォールバック、カテゴリ間の待機は変更していない。要約のLLMプロバイダー・モデルの環境設定も従来通り。Embeddingや意見候補の事前生成は追加していない。

`daily_news_batch.py` は `daily_news_storage.save_daily_news()` を使用する。Google認証ファイルの作成・Google Sheetsへの接続・書込は行わない。Streamlit・RAGの実装やDDLは変更しない。

## 保存と再実行

既存の `app.daily_news` の列を使用し、既存の `UNIQUE(batch_date, news_id)` を維持する。同日の再取得および同一バッチ内の重複をスキップし、保存済み原文や要約を更新しない。別日の同じニュースは従来通り日次履歴として追加する。

アプリと同じPostgreSQLのトランザクションadvisory lockで書込を直列化する。DBの一意制約も重複を防ぐ。新規記事は既存 `PostgresDatabase.provenance()` により `private.migration_batches` / `private.migration_raw_rows` の監査原本と関連付ける（operation=`daily_news_batch_insert`）。この共通監査方式のsource_typeは既存の `streamlit_postgres` を引き継ぐ。記事と監査データを単一トランザクションで保存し、途中失敗は全件ロールバックする。ID欠損は黙って除外せず保存前にエラーにする。接続やSQLの失敗を握りつぶして成功扱いにしない。通信断でcommit結果が不明な場合も再試行時の一意キーで重複を防ぐ。

## GitHub Actions Secrets

本番実行を許可する前に以下を設定する。今回Secretsの登録・Actions実行はしていない。

| Secret | 内容 |
| --- | --- |
| `PGHOST` | Supabaseの実際のDB接続ホスト名（GitHub runnerから接続可能な接続先） |
| `PGPORT` | その接続先のポート |
| `PGDATABASE` | DB名 |
| `PGUSER` | DB接続ユーザー名 |
| `PGPASSWORD` | DBパスワード |
| `SUPABASE_DB_CA_CERT` | 接続先の証明書を検証する信頼済みCA証明書のPEM本文 |

既存の要約用 `GEMINI_API_KEY` / `GROQ_API_KEY` および `LLM_PROVIDER` / `GEMINI_MODEL` の指定は維持する。Google Sheets用 `GOOGLE_CREDENTIALS_JSON` はこのワークフローでは不要。

CA証明書はrunnerの一時ディレクトリへ権限0600で作成し、最後に削除する。`PGSSLMODE=verify-full` と `PGSSLROOTCERT` を必須として、CAチェーンとホスト名を検証する。不足設定・CAファイル欠損・TLSを弱める設定は拒否する。DB接続は環境変数だけを使用し、ローカルの移行用.envやDSNへフォールバックしない。

DBユーザーには既存のサーバー側接続権限が必要。対象は `app.daily_news` の参照・追加、監査用private表2つへの追加、対応するスキーマの利用。既存RLSの下で許可されたサーバー側ロールを使用する。匿名クライアント向けの権限やRLSポリシーを追加・変更する処理は含めない。

TLS仕様: [PostgreSQL libpq SSL Support](https://www.postgresql.org/docs/current/libpq-ssl.html)。Secretsの環境変数への設定: [GitHub Actions Secrets](https://github.com/github/docs/blob/main/content/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets.md)。

## 実行結果と検証

最後のJSON行に `fetched_count`（取得件数）、`saved_count`（確定保存件数）、`duplicate_count`、`failed_count`、`elapsed_seconds` を出力する。従来の要約成功数・RSS概要代替数も保持する。保存トランザクションが失敗した場合は保存0件・対象記事数を失敗件数として報告する。RSS全体取得失敗など件数を確定できない障害は失敗1件として報告する。RSS概要への代替は保存失敗には含めない。

dry-runはDB接続せず、実保存0件、`dry_run_skipped_count` に保存対象件数を記録する。取得と要約自体は通常通り外部通信するため、今回のテストでは実行していない。保存失敗はCLI終了コード1となり、Actionsも失敗する。例外本文・パスワード・接続文字列はバッチの結果JSONへ含めない。

検証はモックを含む138件、および一時ローカルPostgreSQLで10件成功。日次バッチの再実行・同一入力の重複・翌日の追記・原文の不変性・途中失敗時の記事と監査原本のロールバックを確認した。既存移行データ照合28項目も一致。全統合テストはロールバックし、本番Supabaseへの書込・Actions実行・commit・pushはしていない。
