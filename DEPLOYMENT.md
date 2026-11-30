# 無料構成での公開手順

Streamlit Community CloudでWebアプリを動かし、既存のSupabase PostgreSQLとpgvectorへ接続します。ニュース取得と訂正後の同期はGitHub Actionsで実行します。Streamlit Cloudのアプリ作成、Secrets登録、DBへのSQL適用、参加者コードの配布は研究管理者が行ってください。既存DBを初期化する必要はありません。

## 無料で運用する条件

[Community Cloud](https://docs.streamlit.io/deploy/streamlit-community-cloud)自体は無料です。GitHubの標準Ubuntuランナーは公開リポジトリでは無料ですが、非公開リポジトリではアカウントの無料枠を消費します。既存のリポジトリの公開範囲は変更していません。APIは既存のGroq・Geminiの無料枠を使い、有料課金を有効にしないでください。Supabaseも既存のFreeプランを使います。

非公開リポジトリで5分ごとに起動すると、30日間で8,640回です。1回を1分と仮定すると8,640分になり、GitHub Freeの標準Linux約2,000分相当の無料計算枠を上回ります。現在の公式表記は月12 USD相当の計算枠で、標準Linuxの単価は1分0.006 USDです。標準の1時間間隔では720回です。依存関係のインストール、ニュース取得、テスト、他のサービスの利用分も同じ枠を消費します。GitHubのBillingで利用量を確認し、予算の上限到達時に実行を止める設定を有効にしてください。上限到達時は処理が停止する運用で、追加課金を避けます。[公式の料金・無料枠](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

無料サービスの休止やAPI上限、スケジュールの遅延で反映が遅れることがあります。同期ジョブはDBに残り、次回以降に再試行します。

## Supabaseの準備

SupabaseのConnect画面から **Session pooler** の接続情報を取得してください。IPv4で接続でき、有料のIPv4アドオンは不要です。ホストは通常 `aws-...pooler.supabase.com`、ポートは `5432`、ユーザー名は `postgres.<project-ref>` です。実際の値はConnect画面を使ってください。[公式の接続方式](https://supabase.com/docs/guides/database/connecting-to-postgres)

このアプリは接続返却時にセッションを初期化するため、Transaction poolerの6543ではなくSession poolerを使用します。TLSは `verify-full` を維持します。SupabaseのCA証明書本文を `SUPABASE_DB_CA_CERT` に登録すると、一時ディレクトリへ権限を制限して展開されます。Windows上の証明書ファイルパスをCloudへコピーしないでください。

既存のpgvectorスキーマと有効なEmbedding profileを維持してください。新しいモデルへ自動で切り替えたり、既存ベクトルを作り直したりする処理はありません。既存profileがGeminiなら、ローカルの大きな埋め込みモデルをCloudへインストールする必要はありません。旧E5 profileがまだ有効な場合は、既存の `GEMINI_EMBEDDING.md` の検証済み移行手順を先に実施してください。

SQL Editorで、**未適用のファイルだけ**を次の順に実行してください。

1. `migration_tools/003_correction_jobs.sql` — 同期ジョブとリース。
2. `migration_tools/004_speech_style_profiles.sql` — 話し方設定。
3. `migration_tools/005_participant_credentials.sql` — ハッシュ化した参加者ログインコード。

既存のテーブルは削除・再作成しません。これらのSQLは適用済みなら再実行せず、テーブルの存在を確認してください。公開前に、管理下のDBバックアップがあることを確認してください。

## 参加者と管理者のアクセス

参加者IDだけではログインできません。新規登録には招待コードと12〜256文字のログインコードが必要です。ログインコードはランダムsalt付きPBKDF2でハッシュ化して保存し、5回の失敗後は15分間ロックします。

既存参加者には、接続設定のある管理者PCでコードを発行してください。既存IDを本人確認なしで取得する画面はありません。

```powershell
python deploy_admin.py issue-code --user-id P0001 --apply
```

生成されたコードはGit除外済みの `.local_credentials` に保存されます。研究管理者が本人に安全な方法で配布してください。再発行は同じコマンドに `--reset` を付けます。過去の回答や訂正は変更しません。

開発者モードには、参加者としてログインした後に別の管理者コードでの認証が必要です。`ADMIN_ACCESS_CODE` と `REGISTRATION_INVITE_CODE` は、それぞれ異なる推測困難な16文字以上の値にしてください。管理者コードを参加者に配布しないでください。管理機能はサーバー側でも認証を確認し、参加者のDB読み書きは本人に限定します。

対話相手の個人モデルは、研究参加者の同意を得たうえで管理者が明示的に共有した場合だけ利用できます。プロフィール属性の一覧は参加者に出しません。

```powershell
python deploy_admin.py grant-dialogue --owner P0001 --viewer P0002 --apply
python deploy_admin.py grant-dialogue --owner P0002 --viewer P0001 --apply
```

共有は片方向です。双方の分身AIを使う対話には両方向を設定してください。取り消す場合はSQL Editorで対象の `app.avatar_sharing_grants.revoked_at` に現在時刻を設定します。相手のモデルを読む許可は、その人のプロフィールや訂正を編集する許可にはなりません。共有は発言生成時にも再確認されます。

## Streamlit Cloudで設定する項目

Create appから、リポジトリ `yu-makita/news-revision-prototype`、公開するブランチ、エントリーポイント `app.py` を指定します。Advanced settingsでPython **3.12** を選択してください。依存関係はルートの `requirements.txt` からインストールされます。`.python-version` も3.12ですが、CloudのPython選択は画面で確認してください。

Secretsには `.streamlit/secrets.example.toml` の内容をコピーし、すべての `REPLACE_...` を置き換えてください。階層化せず、例と同じトップレベルのキーを使います。主要な項目は次のとおりです。

| 項目 | 内容 |
| --- | --- |
| `APP_ENV` | `public` |
| `LLM_PROVIDER` | 既存の `groq` または `gemini` |
| `GROQ_API_KEY`、`GEMINI_API_KEY` | 既存のAPIキー。GeminiはEmbeddingにも必要 |
| `GROQ_MODEL`、`GEMINI_MODEL` | 現在利用できる既存モデルID |
| `PGHOST`、`PGPORT`、`PGDATABASE`、`PGUSER`、`PGPASSWORD` | Session poolerの接続値 |
| `PGSSLMODE` | `verify-full` |
| `SUPABASE_DB_CA_CERT` | CA証明書本文 |
| `RAG_BACKEND` | `pgvector` |
| `VALUE_SCHEMA_V2_ENABLED` | `1` |
| `CORRECTION_DEFERRED_SYNC_ENABLED` | `1` |
| `ADMIN_ACCESS_CODE`、`REGISTRATION_INVITE_CODE` | 別々の管理者用・新規登録用コード |
| `APP_DB_POOL_MAX_SIZE` | Webでは `2` を初期値にする |

`.env`、`.streamlit/secrets.toml`、Google認証JSON、DBバックアップ、発行コードはGitへ追加しないでください。例示ファイルには実値を入れません。Cloudのファイル領域は永続データ保存先に使わず、プロフィール・回答・話し方・ジョブはSupabaseへ保存します。

## GitHub Actionsの設定

リポジトリのSettingsからActions Secretsへ `PGHOST`、`PGPORT`、`PGDATABASE`、`PGUSER`、`PGPASSWORD`、`SUPABASE_DB_CA_CERT`、`GROQ_API_KEY`、`GEMINI_API_KEY` を登録します。モデルIDはActions Variablesの `GROQ_MODEL`、`GEMINI_MODEL`、プロバイダは `LLM_PROVIDER` で指定します。モデルIDをSecretsに保存しても構いません。

ニュース取得用 `daily_news.yml` は毎朝6時JSTのスケジュールを維持します。訂正ワーカーはSecretsとSQLの準備が済むまで起動しません。準備後、Actions Variablesで以下を設定してください。

| Variable | 設定 |
| --- | --- |
| `SYNC_WORKER_ENABLED` | `true` で有効化 |
| `SYNC_SCHEDULE` | 未設定または `hourly` で1時間ごと。`five_minutes` で5分ごと。`disabled` で定期実行を停止 |
| `SYNC_MAX_JOBS` | 1回の上限。初期値20 |
| `SYNC_MAX_SECONDS` | 新しいジョブを確保する時間の上限。初期値90秒 |

workflow_dispatchでも同じ件数・時間上限を指定できます。実行中のジョブは時間上限だけでは中断せず、最大4分のworkflow timeoutで終了した場合もDBリースの期限後に回収します。ActionsのconcurrencyとDBのSKIP LOCKED・ユーザー別リース・書込前の所有権確認で重複処理を抑止します。失敗は最大5回まで再試行し、上限後も `dead` として原本・ジョブを保持します。管理者画面から再試行できます。

GitHubのscheduleは既定ブランチ上のworkflowで動きます。実行時刻には遅延があり、厳密な5分間隔の保証はありません。公開リポジトリでは長期間活動がないとscheduleが停止する場合もあるため、Actions画面で有効状態を確認してください。[公式のschedule仕様](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## 公開前の確認

管理者がSQLとSecretsを設定したあと、次の順に確認します。

1. 新規登録でBig Fiveと話し方を保存し、ログアウト後に参加者IDとコードで再ログインする。
2. プロフィールから話し方を変え、次の分身AIの発言に反映されることを確認する。
3. ニュース9件の概要確認から意見スライダー、本人意見予測、訂正保存まで進む。
4. Actionsの訂正ワーカーを手動実行し、保存済み訂正の検索反映と共通価値観候補の更新を確認する。
5. 許可された対話相手との対話・訂正保存を確認する。共有のない相手を選べないことも確認する。
6. 一般参加者には開発者モードが出ず、管理者認証後だけ管理UIを利用できることを確認する。

ローカルでの回帰テストは `python -m unittest discover -s tests`、Linuxでの回帰テストはpush後の `App tests` workflowを使います。起動確認は `streamlit run app.py` です。認証失敗、接続失敗、API障害の詳細文字列や接続情報は参加者画面へ表示しません。

## 公式資料

- [Streamlit Community Cloudへのデプロイ](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
- [SupabaseへのPostgreSQL接続](https://supabase.com/docs/guides/database/connecting-to-postgres)
- [GitHub Actionsの料金と無料枠](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [GitHub Actionsのschedule](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
