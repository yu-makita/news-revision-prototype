# Google Sheets全量バックアップとSupabase移行準備

既存アプリのDB接続は変更していません。本番Supabaseへの接続・書込とPineconeへのアクセスは行っていません。

**最新の実投入準備は [POSTGRES_RUNBOOK.md](POSTGRES_RUNBOOK.md) を参照してください。** 現在の投入用成果物は `local_backups/prepared_20261124_postgres_v1/` です。参照不明と複数選択を別表で保持し、原本を変更せず投入可能にしました。PostgreSQL/WASMで49項目を検証済みです。`postgres.py`には読取専用preflight/verifyと、接続先確認・明示フラグが必要な投入処理を追加しました。投入処理の本番実行は未承認・未実施です。

## 今回の取得結果（2026-11-24 JST）

バックアップ: `local_backups/sheets_20261124T000824Z_cf1218e6/`

前段階の生成物（保持済み）: `local_backups/prepared_20261124_final_v2/`

| シート | データ行数（ヘッダー除外） |
|---|---:|
| users | 8 |
| news_history | 618 |
| sessions | 49 |
| corrections | 6 |
| value_feedback | 11 |
| daily_news | 940 |
| correction_evidence | 5 |
| individual_values | 8 |
| common_values | 0 |
| common_value_feedback | 0 |
| correction_revisions | 0 |
| **合計** | **1,645** |

全11シートが存在し、追加シートはなく、全シートを含む2回のGET結果は一致しました。空の3シートもヘッダー付きで保存しました。ただし、アプリやバッチを停止していないため、これは観測上の一致であり、Google Sheets全体のトランザクションsnapshot保証ではありません。本切替時は設計書に従い書込停止して再取得してください。

検査結果:

- 主キー重複・必須キー欠落・必須の所有者参照エラー: 0件。今回の全1,645行を業務表INSERTにも含めています。
- 同じユーザー・session_idの選択イベントが複数ある行: 4行。追記イベントとして全行保存し、どちらかを勝手に削除・現在選択として採用しません。該当セッションのheadは作りません。
- individual_valuesの旧value_feedback参照が見つからない行: 2行（元シートの2行目・5行目）。個別価値観・ID・本文・確認状態をそのまま保存し、参照先を捏造しません。
- correctionsの実ヘッダーは `user_input_text`。既存コードの位置指定書込と照合し、業務表の論理名 `correction_text` へ明示対応します。元列名・列順・セルは原本ファイルと原本表に完全保存します。自動的な本文変更はありません。

前段階の出力は **`load.REVIEW_REQUIRED.sql` / `apply_ready=false`** でした。最新出力では元の問題をreportに残し、参照未解決・現在選択保留を明示的な表へ保存することで `load.sql` を生成しています。旧成果物を修正・上書きしていません。`prepared_20261124_01`・`_02`・`_final` も過去の生成物です。元バックアップは同じ不変snapshotで、再取得や変更はしていません。

## ローカルバックアップ形式

- `snapshot.json`: Sheets API `spreadsheets.get(includeGridData=true)` の最初の全レスポンス。全シートのproperties、元の列順、セル座標、userEnteredValue、effectiveValue、formattedValue、数式、取得された書式・ノート等を保持。
- `verification_snapshot.json`: 2回目の全レスポンス。取得中の変化を比較するための独立原本。
- `rows.json`: シートID・名前・ヘッダー、1始まりの物理行番号、セルオブジェクト配列。途中空行も保持。書式だけの末尾行を含む完全なAPIレスポンスはsnapshot側に残る。
- `manifest.json`: snapshot識別UUID、UTC取得時刻、シート一覧・件数、2回一致判定、各ファイルのSHA256。

空セル、未存在列、空文字、真偽値、数値、先頭ゼロ付き文字列、改行・空白を原本層で区別します。数式の元式と評価値も分離します。エラー数式は原本保全し、業務表への投影を保留します。バックアップはGoogle Drive全体の複製、添付ファイルや過去の編集履歴のexportではありません。現在の11シートの取得可能なセル原本が対象です。

`local_backups/`全体をルート`.gitignore`で除外し、取得・生成時にも `git check-ignore` と `git ls-files` で除外・未追跡を検査します。認証情報はバックアップに含めません。バックアップ・生成SQL・検査レポートには個人情報が含まれるため、ターミナルへの全文出力やGit登録をしないでください。Git除外は暗号化ではなく、ローカルOSのアクセス権下で保存されます。

## 実行方法（ローカル出力のみ）

既存venvのgspread・google-authを利用します。Supabase SDKやDB認証情報は不要です。

```powershell
# Google Sheetsの読取専用取得。出力先は毎回新しいディレクトリ。
venv\Scripts\python.exe -X utf8 -m migration_tools.sheets_backup

# 上記バックアップだけから検査・SQL生成。ネットワーク不要。
venv\Scripts\python.exe -X utf8 -m migration_tools.prepare `
  local_backups\sheets_20261124T000824Z_cf1218e6 `
  --output local_backups\prepared_review_new

# モック回帰テスト。rootの実機検証スクリプトは実行しない。
venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
```

取得はspreadsheets.readonly・drive.readonlyスコープだけを使用します。ローカルの既存サービスアカウントファイル、なければ `.streamlit/secrets.toml` の該当設定を内部で使用し、値は出力しません。同名スプレッドシートが複数なら停止するので、必要時だけ `--spreadsheet-id` を指定します。

終了コードは0=ローカル準備完了、2=取得不一致・欠落またはSQLに要確認事項あり、1=処理失敗。API例外本文・資格情報・セル値は標準出力に出しません。失敗時の途中ファイルも上書き・削除せず、別出力先で再実行します。PowerShellの呼出環境によっては非ゼロがまとめて1に表示されるため、詳細は個人情報を含まないサマリーとローカルreportを確認します。

## SQLと移行仕様

データなしDDL: `migration_tools/001_supabase_schema.sql`

生成器: `migration_tools/build_schema.py`（`schema.py`の固定列仕様から生成。ネットワークなし）

バックアップからの移行生成器: `migration_tools/prepare.py`

生成先にはDDLコピー、`report.json`、`artifacts.json`、`load.sql`または`load.REVIEW_REQUIRED.sql`を保存します。artifactsには生成物のSHA256を記録します。load SQLは原本ファイルそのものをbyteaで格納し、全ヘッダー・物理行・セルJSONをprivate表へ入れ、検査済み行をapp表にも入れます。NUL等でPostgreSQL textに入らない値も元JSONとbyteaから失いません。原セルと型を完全復元する際はappのtext投影ではなくprivate原本を使用します。

| 移行元 | 業務表 |
|---|---|
| users | app.participants |
| news_history | app.news_presentations |
| sessions | app.news_selection_events |
| corrections | app.news_opinion_records |
| value_feedback | app.value_feedback |
| daily_news | app.daily_news |
| correction_evidence | app.correction_evidence |
| individual_values | app.individual_values |
| common_values | app.common_values |
| common_value_feedback | app.common_value_feedback |
| correction_revisions | app.correction_revisions |

各表は設計書の元フィールドを個別のtext列で保持し、`raw_row_id`・`import_batch_id`・`source_ordinal`で原本と物理行へ戻れます。原日時の推測変換はしません。数値・真偽値は業務表ではtext投影ですが、原セル型はprivate層に保持します。旧末尾列がない場合は業務表NULL、原本の「列なし」はそのまま残します。

補助表:

- private.migration_batches / migration_source_files / migration_raw_rows / migration_issues: 取得単位・元ファイル・全行・検査結果。
- app.correction_identities: 旧/v2共通の訂正ID対応。旧訂正本文を架空のv2原本として作りません。
- app.correction_versions / correction_heads: 原本と追記版から作る派生投影。初期版IDが元セルにない場合だけ互換IDを派生保存し、元セルを変更しません。版チェーンが不正・隔離された場合は旧初期版へのフォールバックを禁止。
- app.news_articles / news_sessions / news_session_heads: 記事・セッションidentityと現在選択。複数選択イベントがある場合は全保存・head保留。
- app.individual_value_evidence / common_value_evidence / common_value_heads: 元根拠JSONに対応する所有者・版付きリンク。元版を現在版へ自動付替えしません。
- private.participant_auth_links、app.avatar_sharing_grants: Auth対応・共有許可の空の枠。今回Authユーザー作成や本人対応付けはしません。
- rag.documents / outbox / sync_receipts / embedding_profiles: 次段階の検索投影・同期の空の枠。Embedding生成、Pinecone同期、pgvector追加は行いません。

全所有表に複合キー・所有者FKとRLSを設定し、クライアント書込は許可しません。Auth対応付け後の本人SELECTポリシーのみ定義します。private原本への一般ユーザーSELECTも付与しません。共有許可表は初期状態で読書拒否です。Auth UUIDとP0001等の対応を本人確認前に自動作成しません。

`current_corrections`・`current_individual_values`・`current_common_values`はsecurity_invokerビュー。現在版、分類、本人確認、共通根拠版を条件にします。元unknownをvalueへ変えず、news/news_opinionだけを専用条件で扱います。RLSの実機検証と保存RPC・Repositoryの実装は次段階であり、現行アプリをこのSQLだけで切り替えることはできません。

## 失敗・再実行

- DDLは新しいapp/private/ragスキーマ向け。既存スキーマと衝突すると停止します。DROPや自動修復はしません。
- DDLとloadはそれぞれトランザクション。将来実行する際はPostgreSQL所有者による安全な接続と、SQLクライアントのON_ERROR_STOPが必要です。レビューSQLは未承認のため実行しません。
- loadはadvisory lockと固定UUID・主キーにより、同一batch再実行や他snapshotとの業務キー衝突時に全体を停止します。ON CONFLICT UPDATE・DELETE・TRUNCATEはありません。同じIDへの異内容上書きをしません。
- 重複・欠損・JSON不正はreportに元シート名と行番号だけを記録。該当行も原本層に全件保存し、業務表への投影だけ保留します。依存する行も保留し、FKを壊したまま進めません。
- ハッシュが改変・不一致のバックアップ、11シート不足、読取間変化はprepareが拒否します。SHA256は事故検出用であり、署名や暗号化の代わりではありません。
- 本切替・ロールバック・Pinecone継続・pgvectorは `SUPABASE_MIGRATION_PLAN.md` に従います。特に切替後の新規書込を捨てる単純なSheets切戻しは行いません。

## 今回の検証範囲

既存74件＋新規34件＝108件のモックテストが成功しました。読取専用GET、バックアップ改変、空行・文字列・型・数式保持、キー重複、所有者参照、版分岐・隔離時の旧版復活防止、SQL安全な引用、全列とRLS定義、ネットワークなしのSQL生成等を確認しています。既存テストの「保存しました」というログはモックの動作です。

上記108件に加え、現在はPostgreSQL 19.0のPGlite/WASM版でDDL・全量INSERT・照合・外部キー・RLS・再実行・DDLごとのロールバックの49項目も成功しています。Supabase固有Auth部分はローカルfixtureです。実Supabaseの接続・権限・TLS・JWTや本番反映は未検証です。設定後に読取専用preflightで接続先を確認し、別途承認を得てから投入してください。

参考仕様: [Sheets spreadsheets.get](https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets/get)、[GridData](https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets/sheets#GridData)、[Supabase PostgreSQL接続](https://supabase.com/docs/guides/database/connecting-to-postgres)。
