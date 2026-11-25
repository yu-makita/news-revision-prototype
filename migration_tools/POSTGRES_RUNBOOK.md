# Supabase実投入の準備・実行手順

2026-11-24。今回行ったのはローカル準備とローカルPostgreSQL検証。**本番Supabaseへは接続・書込していません。Google Sheets/Pineconeにも変更を加えていません。**

## 最新の投入成果物

`local_backups/prepared_20261124_postgres_v1/`

- `001_supabase_schema.sql`: 元11シートの全列＋原本・版・参照解決・現在選択判定・RLS。
- `load.sql`: 11シート1,645行、ヘッダー込み1,656物理行、元3ファイルのバイト列、派生関連、検査結果。
- `report.json`: 元の問題を消さず、取り扱いを明記した検査結果。
- `verification.json`: 全列・元ID・訂正文・評価・履歴・行順を比較する期待値（個人情報を含む）。
- `artifacts.json`: 各生成物のSHA256、原snapshot対応、接続先承認が別途必要であること。
- `checks.json`: 共通の読取照合SQL。ローカル統合検証用。

元の `prepared_20261124_final_v2/` と取得バックアップは変更していません。最新SQLは問題を隠して旧レビューSQLの名前だけ変えたものではありません。次の2つの解決状態表を追加しています。

| 元データの状況 | 保持方法 |
|---|---|
| 旧評価行がない個別価値観2件 | original feedback_id・本文・確認状態をそのまま保存。individual_value_feedback_linksにunresolved_legacy_reference、matched_feedback_id=NULL。存在しない評価は作らない |
| 同一sessionの複数選択4行 | news_selection_eventsへ全行保存。news_selection_resolutionsはambiguous_history。news_session_headsを作らず現在選択だけ保留 |
| 元列名user_input_text | ヘッダー・セル原本を保持しcorrection_textへ明示対応。本文を変えない |

これらは移行できない行ではなく、保存可能な履歴・未解決参照です。そのため`apply_ready=true`ですが、**本番書込の許可を意味しません**。その他の重複・欠損・版分岐などは引き続き停止対象です。

## 検証結果と限界

- 既存108件のモックテストを維持。
- PGlite 0.6.0のPostgreSQL 19.0/WASMエンジンでDDL・全実データINSERT・SELECTを実行。全11業務表の全列、原本ファイルのバイトhash、全セルのhashと行番号、版と関連、RLS有効化・invokerビューを照合。
- 同一batch再投入・DDL再実行の安全な拒否、外部キーによる所有者分離、認証なし/未対応ユーザーの非表示、本人行のみ表示、他人データ・原本表・クライアント更新の拒否を確認。
- Supabase固有のauth.users/auth.uidとanon/authenticatedロールだけはローカルfixture。PostgreSQLのSQL・制約・RLSはモックではありません。
- DDL失敗時のロールバックも含め49項目が成功。結果は `postgres_integration_atomic_result.json` に保存しました。
- 実際のSupabaseのPostgreSQL版・Auth/JWT・TLS・接続プール・権限については未確認。本番接続先が設定されていないためです。PGlite結果はSupabase実機検証の代用にはしません。

ローカル再検証（Supabaseへは接続しない）:

```powershell
# PGliteだけを導入。npmの実行可能パスは利用環境に合わせる。
Push-Location migration_tools\integration
npm ci --ignore-scripts --no-audit --no-fund
Pop-Location
node --max-old-space-size=4096 migration_tools/integration/run.mjs `
  local_backups/prepared_20261124_postgres_v1 postgres_integration_new_result.json
```

結果ファイルは新規作成のみ。同じ名前の結果を上書きしません。DBはローカルメモリ内で閉じ、元バックアップを更新しません。

## ユーザー側で必要な設定

環境変数・root `.env`・`.streamlit/secrets.toml`の調査ではSupabase接続設定はありませんでした。

1. Supabase DashboardのConnectから、対象プロジェクトのPostgreSQL接続先を確認する。**Project URLやanon/service_role API keyではなくDB接続情報**が必要。
2. Direct接続、またはIPv4が必要ならSession poolerを使用する。今回のDDL・一括投入でTransaction poolerを使わない。
3. ホスト、ポート（通常5432）、DB名、DBユーザー、DBパスワード、TLS検証用CAを設定する。Session poolerではユーザー名の形式がDirectと異なる場合があるためDashboard記載に従う。
4. `migration_tools/connection.env.example`を`migration_tools/.env`へコピーしてローカルで編集する。環境変数が最優先。パスワードをチャットやコマンド引数へ貼らない。PGPASSFILEも利用可能。
5. DBユーザーにはスキーマ・表・関数・ポリシー作成とGRANTが可能な移行権限が必要。anon/authenticatedとauth.users/auth.uidはSupabase側の既存オブジェクトを使い、自動作成しない。
6. private/app/ragスキーマが既に存在する場合は停止する。既存スキーマをDROP・上書きせず、別途競合を確認する。

`migration_tools/.env`・`.pgpass`、`local_backups/`、検証用node_modulesはGit除外済み。パスワードを含むDSNは任意のSUPABASE_DB_DSNでも設定できますが、表示はしません。PGSSLMODE=verify-fullを必須とし、SSL検証を無効化しません。

## 次に実行する読み取り専用コマンド

```powershell
venv\Scripts\python.exe -m pip install -r migration_tools/requirements-postgres.txt

# オフライン設定確認。資格情報は表示せず、ネットワーク接続しない。
venv\Scripts\python.exe -X utf8 -m migration_tools.postgres check-config

# 設定後の接続先・必要権限・既存スキーマをREAD ONLYで確認。
venv\Scripts\python.exe -X utf8 -m migration_tools.postgres preflight `
  --artifacts local_backups/prepared_20261124_postgres_v1 `
  --output local_backups/preflight_supabase.json
```

preflightはhost:port/database、DB OID、PostgreSQLバージョン、DDL対象、11シート別件数、衝突を報告します。パスワードや原文は出しません。**このレポートを確認してから、別途本番書込の許可を得ます。** 現時点では未実行です。

## 承認後だけ実行する投入コマンド

以下は今は実行しません。TARGETはpreflightが示した接続先文字列そのものです。秘密値ではありません。

```powershell
venv\Scripts\python.exe -X utf8 -m migration_tools.postgres apply `
  --artifacts local_backups/prepared_20261124_postgres_v1 `
  --plan local_backups/preflight_supabase.json `
  --confirm-target "TARGET_HOST:5432/postgres" `
  --acknowledge-remote-write
```

接続先・DB OID・snapshot・成果物hash・既存スキーマ・ローカル検査を再確認します。DDLとINSERTを同じトランザクションで実行し、**COMMIT前に全照合を行い、不一致ならDDLごとROLLBACK**します。SQLの外側BEGIN/COMMITだけを除去し、本文中のCRLF等は変えません。保存済み原本をUPDATE/DELETEする処理はありません。既に投入済みの場合は再投入を停止します。

投入後は独立した読み取り専用照合も実施します:

```powershell
venv\Scripts\python.exe -X utf8 -m migration_tools.postgres verify `
  --artifacts local_backups/prepared_20261124_postgres_v1 `
  --output local_backups/verification_supabase.json
```

件数・全列・ID・訂正原文・価値観評価/確認状態・版履歴・参照・物理行番号・原本バイトhash・RLS設定を比較し、結果には件数と一致/不一致だけを記録します。照合SQLと期待値はPython実接続処理とローカル実PostgreSQL検証で共用します。

## 移行後も別途必要なこと

今回は取得済みsnapshotのコピー準備で、アプリの保存先・認証・Pineconeは切り替えていません。11/24取得以降のSheets追記は含みません。本切替ではバッチ・画面書込を停止し、最新snapshotまたは差分を安全に取り込む計画が必要です。別snapshotをそのまま重ねて既存キーを上書きしません。

GitHub Actionsの対象経路、専用ロール、新規ニュースの原本保持、アダプターと切替条件は `GITHUB_ACTIONS_MIGRATION.md` に記載しました。現在のworkflowをそのままSupabaseへ向けることはしません。

## 今回の変更ファイル

- `build_schema.py`・`001_supabase_schema.sql`: 未解決評価参照と選択履歴の判定状態を別表に追加。
- `prepare.py`: 問題ごとの保持方針、解決状態のINSERT、全列照合期待値、成果物hashの生成。
- `verification.py`: 原本バイト・セル・ID・本文・評価・版・関連・RLSを比較する共通読取処理。
- `postgres.py`: オフライン設定確認、READ ONLY preflight/verify、明示承認後の原子的実行とCOMMIT前照合。
- `requirements-postgres.txt`・`connection.env.example`: DBドライバーと秘密値を含まない設定例。
- `integration/package.json`・`package-lock.json`・`run.mjs`: バージョン固定のローカルPostgreSQL実行・統合検証。
- `README.md`・本書・`GITHUB_ACTIONS_MIGRATION.md`: 最新成果物、設定・実行手順、自動取得移行の範囲。
- `../tests/test_supabase_migration.py`: SQL実行器がCRLF原文を変えないことの追加確認（既存108件のまま）。
- `../.gitignore`: 接続用秘密設定と検証依存のGit除外を追加。

アプリ本体・既存workflow・旧バックアップ・旧レビューSQLは変更していません。生成した個人データは全てGit除外領域内です。

参考: [Supabase接続方式](https://supabase.com/docs/guides/database/connecting-to-postgres)、[PGlite](https://pglite.dev/docs/)、[psycopg transaction](https://www.psycopg.org/psycopg3/docs/basic/transactions.html)。
