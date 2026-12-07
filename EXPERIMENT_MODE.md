# 評価専用の予備実験（pilot-evaluation-v3）

## 役割と進行

- 通常ニュース推薦・通常対話：自由に利用・訂正し学習する。
- 実験モード：その時点の分身AIを評価する。訂正3・3・4回の学習フェーズはない。
- 認証済み管理者・開発者：本人が確定した評価回答を任意の時点で明示的にRAGへ取り込む。

「実験を開始・再開」で参加者ごとの新方式実験を作成・復元しT0を開始する。
各時点はニュース5件と対話3テーマ（各6発言）の8枠。T0完了後はT1開始待ちとなる。
通常モードで自由に学習し、研究者が決めた時点で「T1の評価を開始」を押す。
T2・T3も同じ。直前の8枠が未完了なら開始できない。T3の8枠完了で全32評価が完了する。
次の時点は自動開始せず、訂正回数・同期成功を開始の強制条件にしない。
同期状況は開始時に記録するため、比較条件を揃えたい場合は研究者が成功を確認して開始する。

いつでも「通常モードへ戻る（実験を一時中断）」で中断でき、確定済み回答・進捗を復元できる。
新方式の実験IDは `experiment.evaluation_runs` で参加者に一意に関連付ける。
背景は実験画面だけ淡い黄色。認証・本人スコープは従来どおり。

## 必要なSQLと設定

既存の001〜007・009を適用済みのDBに、追加の
`migration_tools/010_experiment_evaluation_only.sql`、続けて `migration_tools/011_completed_mode_usage.sql` 全文をSQL Editorで実行する。
本改修では本番に適用していない。まず対象DBとバックアップ・適用履歴を確認すること。
007は再実行用ではないため、適用済みの001〜007を再実行しない。008は不要。
009は変更せず、旧記録をそのまま保持する。

010は以下の4テーブルを追加する。既存テーブルや行を削除・更新しない。

- `experiment.usage_tracking`：利用計数を開始した日時。再適用でも日時は変わらない。
- `experiment.normal_usage`：通常の意見確定と最初の対話発言。参加者・種類・セッション・記事の一意キー。
- `experiment.evaluation_runs`：新方式の参加者と実験の対応。
- `experiment.evaluation_imports`：評価ID、参加者、時点、学習原本ID、取り込み日時、対応する同期ジョブID、固定の同期完了日時、実行時進捗・バッチID・対象件数、本人情報だけの原文。

RLSを有効化しPUBLIC/anon/authenticatedの直接アクセスを撤回する。接続は既存のサーバー側設定を使用する。
`CREATE TABLE IF NOT EXISTS` で再実行可能だが、異なる定義で既存の同名テーブルがある場合は自動修復しない。
通常モードの計数は010未適用なら記録せず、新方式実験画面は準備案内を表示する。

学習取り込み・ワーカーには既存の `VALUE_SCHEMA_V2_ENABLED=1`、`RAG_BACKEND=pgvector` が必要。
通常訂正の非同期保存には `CORRECTION_DEFERRED_SYNC_ENABLED=1` を使用する。
APIキー・モデルID・設定ファイルは変更していない。

## 評価と回答

ニュース：主軸7段階＋別視点3件、旧候補形式のフォールバック、意見一致・有効な主軸位置差、理由一致度1〜5／評価不可を維持する。
本人が選択・入力した意見を確定してから、別ボタンでAI予測を生成する。
予測への引数は参加者ID・記事・共通候補のみ。本人回答、理由、評価点、評価コメントは渡さない。

判断理由は初期表示から自由記述できる。AIの3〜5件の候補は任意の補助で、複数選択可能。
理由未回答でも進める。候補生成時も自由記述を保持する。「その他」の追記と「該当なし」の意見入力は該当選択時だけ表示する。
候補・選択・自由記述・その他を分離して保存し、下書きを復元する。候補そのものは本人情報ではない。

対話：野球・DeNA／個人経験／ランダムニュースの3テーマ。固定の中立的意見交換相手、6発言、本人の2・4・6番目に結論・理由・本人らしさ1〜5／評価不可。
発言ごとの保存、既存のペルソナスナップショット、訂正・評価尺度・生成処理は変更していない。
実験対話は今回の取り込み対象外。対話履歴・評価点・コメントは取り込まない。通常対話モードで本人が訂正した情報の学習は従来どおり。

## 通常利用の計数と不明値

通常ニュース利用は最後の保存が成功した記事×セッションを1件、通常対話利用は最後の保存が成功したセッションを1件とする。
途中の選択・意見確定・発言生成・途中離脱だけでは増やさない。最終保存の再送は固定キーで重複除外する。
管理者ユーザー別記録と実験画面に「ニュース推薦モード利用回数」「対話モード利用回数」を表示する。

過去の通常ニュース保存原本と、訂正が保存された対話セッションも重複排除して計上する。
過去の訂正なし保存対話は記録がないため復元不可。表示は確認できた保存済み件数であり、完全な過去累計は推測しない。
新しい最終保存記録には011が必要。010以前の途中操作記録は削除せず、利用回数の計数には使わない。
通常ニュース利用から旧実験内学習を除外し、実験評価・取り込みは通常利用記録を作らない。

通常対話訂正数はapp.correction_evidenceの本人由来dialogue原本でhas_user_correction=trueの件数。
ニュース意見訂正数はnews_opinion_recordsとnewsのcorrection_evidenceを訂正IDで重複排除し、旧実験内学習と取り込みを除外する。
選択回答も含め、文章編集のある件数はnews_text_correctionsに分離する。
新しいスナップショット・CSVにはusage_definition=completed_save_v1を記録し、旧定義の保存済みスナップショットを書き換えない。

## 固定スナップショット

各時点の開始時に `experiment.checkpoints.snapshot` JSONBへ次を保存する。

- `evaluation_point`, `evaluation_started_at`, `protocol`
- `news_usage`, `dialogue_usage`, `dialogue_corrections`, `news_corrections`
- `imported_evaluations`（同期成功済み評価ID数）, `registered_imports`（取り込み原本登録数）
- `rag_sync`（ジョブ状態別件数）
- `usage_complete`, `usage_tracking_started_at`, `observed_news_usage`, `observed_dialogue_usage`

利用件数・同期件数は単一SQLの同一DBスナップショットで取得する。実験行ロックで同じ時点の二重開始を防止する。
開始済みの時点は再実行しても既存snapshotを返し、通常学習・取り込み後も更新しない。
旧checkpointの `correction_count/count_source/snapshot` はそのまま。新方式のcorrection_countは保存済み通常ニュース訂正原本の件数で、進行条件に使わない。
開始後の通常操作、訂正保存・変更、同期完了、評価取り込みは保存日時と識別子から結果画面で確認できる。
モデル全体を過去へ巻き戻す機能ではない。複数日の評価中に通常学習や同期を行えば、その後の生成条件は変わり得る。

## 管理者の一括取り込み

管理者専用ログイン→研究データ管理→ユーザー別記録で参加者を選択→「実験ニュース評価データの学習取り込み・結果を開く」。
またはサイドバー「実験モード」で参加者を指定する。
「結果・CSV」で対象実験を選択し「実験ニュース評価データの学習取り込み」を開く。
T0〜T3を複数選択して絞り込み、未取り込み一覧のチェックボックスでニュースを任意に複数選ぶ。
「すべて選択」「選択解除」も使える。件数制限・ランダム選択はない。
対象と件数の確認チェック後、「選択したニュース回答を一括取り込み」を押す。
登録済みの同期待ち／同期中／失敗はチェック対象から外し別一覧に残す。成功時だけ完了履歴へ移動する。
履歴には評価ID・元の時点・ニュースタイトル・本人回答・取り込み日時・RAG同期完了日時を表示し、元の評価原本を全文確認できる。
完了済みの再取り込み操作はない。失敗は同じジョブの再試行で扱い、新しい学習原本は増やさない。
T0完了後T1開始前でも、本人回答が確定済みなら評価途中でも取り込める。途中取り込みは実行時のpoint/phaseと影響フラグを記録する。

取り込むのは本人が確定した意見・選択した理由・本人の自由記述・その他の追記のみ。
AI予測、未選択の理由候補、AI対話発言、評価点数・コメントは学習原文に含めない。
旧形式の本人判断理由は本人入力として読み取れる。評価原本JSONは変更しない。

評価IDごとに固定したcorrection_idで価値観v2の訂正原本を作り、`rag_sync`ジョブと取り込み履歴を同一トランザクションで確定する。
一括処理の途中失敗では全件ロールバック。成功後の再実行は取り込み履歴と評価ID一意制約でスキップする。
同時実行は実験行ロックで直列化する。評価回答の確定も同じ実験行をロックする。
AI価値観の自動抽出・確認済み価値観の新規生成は行わず、本人回答のRAG記憶だけを予約する。
ワーカーは既存 `correction_worker.py` とGitHub Actionsを再利用する。
画面の更新ボタンで状態を再取得する。retry/deadの場合は「失敗した取り込み同期を再試行」で、対象実験・選択時点の取り込みジョブだけを再試行待ちへ戻せる。
同期成功済み件数と登録済み件数は別。登録だけでRAG同期完了とは扱わない。
ワーカーの成功確定と同じトランザクションでevaluation_imports.synced_atを初回だけ固定する。対応するjob_idも保存し、別revisionのジョブと混同しない。

## 結果とCSV

実験概要に参加者ID・状態・評価時点・完了枠数・現在の通常利用数・同期成功済み取り込み件数を表示する。
T0〜T3の比較表は、各時点の評価点と開始時の学習スナップショットを対応付ける。
ニュース：一致率・平均有効主軸位置差・理由一致度と各有効件数。
対話：テーマごとの結論・理由・本人らしさの平均と有効件数。既存グラフを維持する。
未実施は未評価、評価不可は平均から除外し0点にしない。旧時点の学習状況は不明。
個別評価は時点付きの全文表示と10件ごとの閲覧を維持する。

2つのCSVを維持する。既存の原本・内部列・時点ラベルを削除せず、上記snapshot項目と平均位置差／有効件数を追加する。
個別CSVには明示的な評価日時・対象・本人回答／理由・AI予測／理由・対話発言／採点・コメント列も追加する。
比較CSVは時点×ニュース／対話テーマで学習状態と平均点を比較できる。欠けた過去の学習状況は文字列「不明」。

## 旧方式との互換性

旧pilot-v2と手動実験は別IDの結果として参照する。新方式へ評価や学習回数を転記・再解釈しない。
旧 `automatic_runs/learning_steps`、評価原本、チェックポイント、学習に保存済みの通常データは保持する。
新方式の画面・ストアから旧方式へ評価・学習を追加することは拒否する。
旧実装と回帰テストは互換性検証用に残すが、通常の実験入口は新方式を使用する。

## ローカル検証

```powershell
# テスト専用プロセスでCORRECTION_DEFERRED_SYNC_ENABLED=0を指定して既存の同期保存テストを実行。
# 遅延同期のテストは自身のfixtureで有効化する。設定ファイルは変更しない。
.\venv\Scripts\python.exe -X utf8 -c "import os,unittest; os.environ['CORRECTION_DEFERRED_SYNC_ENABLED']='0'; r=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover('tests')); raise SystemExit(not r.wasSuccessful())"
node migration_tools/integration/runtime_server.mjs local_backups/prepared_20261124_postgres_v1 experiment_evaluation
```

統合検証は127.0.0.1限定の識別子付きPGliteへ010を適用し、32評価、明示開始、固定snapshot、
通常利用の冪等性、取り込み失敗ロールバック・再送・同期・原本保持・010再適用を確認する。
既存移行データ28照合項目の不変を確認し、本番DBに書き込まない。
実Gemini・実Embedding・実Supabase・ブラウザでの操作感は別途実験者が確認する。

## 今回の変更ファイル

- 新方式の進行・取り込み：`experiment_evaluation.py`（追加）、`experiment_progress.py`（旧方式による新方式実験の誤採用を除外）
- 通常利用の計数：`experiment_usage.py`（追加）、`pages/avatar_page.py`、`pages/dialogue_page.py`
- 実験画面・結果・CSV：`pages/experiment_page.py`、`experiment_ui.py`、`experiment_results.py`（追加）、`experiment_protocol.py`
- 管理者の利用件数・履歴：`pages/admin_page.py`、`research_data.py`、`research_history.py`、`history_presentation.py`
- 取り込みの同期完了日時：`correction_jobs.py`（実験取り込みIDの成功時だけ追加処理。通常対話の訂正学習処理は変更しない）
- SQL：`migration_tools/010_experiment_evaluation_only.sql`（追加）。009は変更しない。
- 自動テスト：`tests/test_experiment_evaluation.py`、`tests/test_experiment_import_selection.py`（追加）、
  `tests/test_experiment_ui.py`、`tests/test_experiment_news_reasons.py`、`tests/test_participant_flow.py`、
  `tests/test_dialogue_access.py`、`tests/test_news_opinion_flow.py`、`tests/test_research_data.py`
- 隔離DB検証：`migration_tools/integration/experiment_evaluation_tests.py`（追加）、
  `migration_tools/integration/experiment_tests.py`、`migration_tools/integration/runtime_server.mjs`

## ローカル動作確認の順序

1. 接続対象とバックアップ、001〜007・009の適用履歴を確認する。
2. 検証対象DBに010、続けて011全文を手動適用する。既存007・009を上書き・再初期化しない。
3. 既存のDB/API設定と `VALUE_SCHEMA_V2_ENABLED=1`、`RAG_BACKEND=pgvector`、
   `CORRECTION_DEFERRED_SYNC_ENABLED=1` をアプリとワーカーで揃える。秘密値は画面・ログに出さない。
4. プロジェクトのPowerShellでアプリを起動する：
   `.\venv\Scripts\python.exe -m streamlit run app.py`
5. 別のPowerShellで既存ワーカーを起動する：
   `.\venv\Scripts\python.exe -c "from runtime_settings import configure_certificate; configure_certificate(); from correction_worker import main; raise SystemExit(main(['--serve','--poll-seconds','5']))"`
6. 参加者で実験を開始しT0を完了する。T1が自動開始せず待機することを確認する。
7. 管理者で「結果・CSV」→実験ニュース評価データの学習取り込みを開き、T0の任意3件を選択して確認・実行する。
8. 同期中一覧を確認し、更新後に3件が完了履歴へ移り、未取り込みが2件になることを確認する。
9. T1を開始し、開始時の同期完了件数が3件で固定され、結果・両CSVにも反映されることを確認する。

今回、上記の本番SQL適用・設定変更・実API操作・ブラウザ手動確認・commit・push・デプロイは行っていない。

## 利用回数の定義変更（011）

利用回数は途中の意見確定・対話開始ではなく、通常モードの最終保存が成功した記録で集計する。
ニュースは記事×セッション、対話はセッションで重複排除する。評価モードの操作は含めない。
管理者ユーザー別記録と実験画面には「ニュース推薦モード利用回数」「対話モード利用回数」を表示する。
`011_completed_mode_usage.sql` は最終保存用の completed_usage と計測開始日時の列を追加し、以前の途中操作の記録は削除せず計数から外す。
最終保存成功後にだけ記録し、失敗・途中離脱・再表示・同一保存の再送は件数を増やさない。
過去のニュース保存記録、訂正が保存された対話のセッションも同じキーで重複排除して集計する。
過去に訂正なしで保存した対話は履歴そのものがないため復元できない。表示値は確認できた保存済み件数であり、完全な過去累計を推測しない。
既に固定された評価開始時スナップショットは書き換えず、011適用後に開始する時点から新定義を使用する。
本番への適用は今回実施していない。010適用済みDBで011全文を手動適用してから確認する。
