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
3. `migration_tools/005_participant_credentials.sql` — 将来ログインコード方式を再導入する場合の認証情報。今回のIDのみの予備実験では適用・コード発行は不要です。適用済みのテーブルや認証情報は残してください。
4. `migration_tools/006_basic_profiles.sql` — 既存の参加者表に表示名・所属・役職の3項目を追加。年齢は既存カラムを使います。

既存のテーブルは削除・再作成しません。これらのSQLは適用済みなら再実行せず、テーブルの存在を確認してください。公開前に、管理下のDBバックアップがあることを確認してください。

## 参加者と管理者のアクセス

予備実験では、既存の参加者IDだけでログインできます。ログインコードの入力・発行・再発行は不要です。新規登録にも参加者用ログインコードの設定はなく、登録招待コードだけは維持しています。新規登録への入口はサイドバーにあります。

この方式は本人確認を行いません。他人のIDを知る人がその人としてログインし、回答やプロフィールを利用できるため、本番公開向けの安全な認証方式ではありません。予備実験では公開URLと参加者IDの配布先を限定し、参加者にも本人確認がないことを説明してください。機密性が必要な研究データを不特定多数がアクセスできる環境で扱う用途には使わないでください。

セッション内の本人IDに対する読み書き制限と開発者モードの管理者認証は維持しています。対話では他の登録ユーザーの分身AIを自由に選べますが、訂正できるのは自分の分身AIの発言だけです。これらはIDを名乗った人の本人確認の代わりにはなりません。既存の回答・訂正・価値観・話し方設定を削除・初期化する処理はありません。

将来コード方式を再導入するため、認証テーブル、ハッシュ化・検証・ロック機能、発行CLIは残しています。以下は再導入時に使う任意の管理コマンドで、今回のログインには必要ありません。

```powershell
python deploy_admin.py issue-code --user-id P0001 --apply
```

生成されたコードはGit除外済みの `.local_credentials` に保存されます。研究管理者が本人に安全な方法で配布してください。再発行は同じコマンドに `--reset` を付けます。過去の回答や訂正は変更しません。

通常ログイン画面の「管理者モードへ」から管理者専用ログイン画面を開きます。参加者IDは不要です。認証後はまず読み取り専用の研究データ管理画面を表示し、その画面には表示モードの切り替えを出しません。「ニュース推薦の動作確認へ」で参加者向け画面へ移動でき、認証済みならユーザー／開発者を切り替えられます。参加者ログイン後のサイドバー「開発者モードを使う」からも管理者コードで認証できます。研究データ管理との往復で入力途中の回答を保持します。「管理者ログアウト」で権限を解除し、通常ログインへ戻ります。管理者の認証状態と参加者IDは別々に管理します。

管理画面にはダッシュボード、全ユーザーの履歴、ユーザー別記録、全データ・CSV出力、同期ジョブの5タブがあります。許可リスト内で実在する37の研究テーブル・ビューを対象とし、認証テーブル・移行原本・APIキー・パスワード・リーストークンを除外します。DB取得は管理者権限チェック後、READ ONLYトランザクション内で実行します。編集・削除・再同期・AI抽出処理は呼びません。

全体・個別の履歴は同じHistoryQueryを使い、DBでユーザー・種類・JST期間を絞って最新順にページ分割します。ニュース意見記録と訂正原本はuser_idとcorrection_idで照合し、意見記録を優先して二重表示しません。価値観の原評価と個別価値観の投影はfeedback_idおよび既存の関連表で対応づけます。RAG複製は操作履歴に含めません。ニュース提示は同一ユーザー・セッション・保存日時のバッチとしてまとめます。改訂は別の変更履歴として保持し、保存時の原本と現在有効な状態を詳細内で区別します。日時不明の履歴は保存値を保持して末尾へ表示し、期間絞り込みでは除外します。表示名は現在のプロフィールです。履歴は日時・参加者・種類・概要の4列で一覧表示します。表の直上の共通ツールバーでキーワード検索とCSV出力を操作し、「絞り込み」ボタン内で記録種類を1つ選択（すべて、または1種類）、参加者・JST期間を指定して、DB側で検索します。検索語の%・_はワイルドカードとして展開せず文字として扱います。表の下で件数、25／50／100件の表示件数、先頭／前／次／末尾のページ移動を操作します。条件や表示件数の変更で先頭へ戻り、ページ移動時には条件を維持します。全データ・CSV出力も同じ操作部品を使います。行を選ぶと項目名／保存内容の2列表で本文・理由を全文確認でき、CSVもページ単位で出力できます。通常の履歴画面にはJSON・内部キー・テーブル名を出しません。生データは「全データ・CSV出力」で確認します。

選択中のタブだけがレコードを取得し、25〜100件単位でページ分割します。CSVは現在のページだけをUTF-8 BOM付きで保存します。JSONBやJSON文字列も詳細表示できます。日時はJST・保存値を併記し、UTCを追加表示できます。タイムゾーンのない旧日時は保存元を特定できないため、UTC／Asia/Tokyoの解釈を明示的に選択します。日時のない表は日時フィルターを解除して閲覧してください。

対話全文はDBに永続保存されていません。全ユーザーの履歴・ユーザー別記録には保存済みの訂正対象発言・訂正後発言・直前発言・話題・理由などだけを表示します。同期ジョブにはupdated_at列や自由形式の結果本文がないため、保存済みの状態・作成／完了／次回実行日時・試行回数・エラーコードを表示します。保存されていない情報は生成しません。

今回の予備実験では、ローカルの `.env` とCloudのSecretsに `ADMIN_ACCESS_CODE="0000"` を設定します。アプリ本体にコードの既定値は埋め込みません。CloudのSecretsは管理者自身が変更してください。`0000` は容易に推測できる暫定コードであり、専用URLも強いアクセス保護にはなりません。公開URLを限定し、本番で使う場合は管理者コードを十分に強い値へ変更してください。`REGISTRATION_INVITE_CODE` は引き続き別の16文字以上の値を使用します。管理機能のサーバー側認証と本人以外への書き込み拒否は維持します。

対話相手には、自分以外の登録済みユーザーが表示されます。ユーザーモード・開発者モードともに、`grant-dialogue` による事前操作や `app.avatar_sharing_grants` の共有許可は不要です。既存の共有テーブルや管理コマンドは削除しませんが、対話相手の一覧・ペルソナ取得・発言生成の許可判定には使用しません。

対話相手一覧には表示名・年齢・所属・役職の登録済み項目と参加者IDを表示します。表示名が空欄ならIDで表示し、同名でもIDで区別できます。Big Five・価値観・RAG検索結果は直接表示せず、発言生成の内部処理に使います。訂正できるのは自分の分身AIの発言だけで、保存先もログイン中の参加者のままです。相手のプロフィールや訂正履歴を編集する機能は追加しません。

サイドバーの「プロフィール設定」から氏名・表示名、年齢、所属・部署、役職・立場、既存のBig Five・話し方を編集できます。表示名は必須、年齢・所属・役職は任意です。既存ユーザーの未登録項目は空欄のままログインでき、IDや過去の履歴は名前の変更によって変わりません。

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

1. 新規登録でBig Fiveと話し方を保存し、ログアウト後に参加者IDだけで再ログインする。既存参加者もコードを発行せず従来のIDでログインできることを確認する。
2. プロフィールから話し方を変え、次の分身AIの発言に反映されることを確認する。
3. ニュース9件の概要確認から意見スライダー、本人意見予測、訂正保存まで進む。
4. Actionsの訂正ワーカーを手動実行し、保存済み訂正の検索反映と共通価値観候補の更新を確認する。
5. 共有許可を事前に登録せず、他の登録ユーザーを選んで対話を開始できることを確認する。相手の発言には訂正ボタンがなく、自分の発言だけを訂正・保存できることも確認する。
6. 一般参加者には開発者モードが出ず、管理者認証後だけ管理UIを利用できることを確認する。

ローカルでの回帰テストは `python -m unittest discover -s tests`、Linuxでの回帰テストはpush後の `App tests` workflowを使います。起動確認は `streamlit run app.py` です。認証失敗、接続失敗、API障害の詳細文字列や接続情報は参加者画面へ表示しません。

## 公式資料

- [Streamlit Community Cloudへのデプロイ](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
- [SupabaseへのPostgreSQL接続](https://supabase.com/docs/guides/database/connecting-to-postgres)
- [GitHub Actionsの料金と無料枠](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [GitHub Actionsのschedule](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
## RAGがAPI呼び出し前に失敗する場合

Cloudのサーバーログで `"event": "rag_failure"` を検索してください。画面には表示しません。
`stage` は `pgvector.search_initialization`（接続・初期化）、`pgvector.profile_query`（有効世代のDB照会）、
`pgvector.profile_validation`（有効化・照合・モデル一致）、`pgvector.embedder_initialization`（モデル準備）、
`embedding.sdk_setup`（SDKのimport・設定）、`embedding.api_key`（キー取得）、
`embedding.client_setup`（SDKクライアント作成）、`embedding.api_request`（API呼び出し）を区別します。
内側と外側の段階で同じ失敗が記録される場合は、最初の行が詳しい失敗箇所です。
ログには例外の型・SQLSTATE・許可されたバックエンド名・キーの有無だけを記録し、
例外本文、トレースバック、キー、接続先、参加者ID、検索文章は記録しません。

Secretsの `GEMINI_API_KEY` と `RAG_BACKEND` はTOMLのトップレベルに配置します。
`[gemini]` 等のテーブル内には入れません。アプリは起動時にトップレベルのSecretsを環境変数へ取り込みます。
ローカルにはGit除外の `.env` と `migration_tools/.env` の補完がありますが、Cloudには通常ありません。
`runtime_settings.setting()` は環境変数を優先し、上記ファイルを補完に使います。
