# 訂正の必須保存と永続後続処理

## 境界と互換性

本番への `migration_tools/003_correction_jobs.sql` 適用は今回実行していない。`CORRECTION_DEFERRED_SYNC_ENABLED` の既定値は0で、追加DDL・ワーカーの準備前は既存経路を維持する。新経路は `VALUE_SCHEMA_V2_ENABLED=1` と `RAG_BACKEND=pgvector` を必要とする。追加DDLなしでフラグを有効化した場合はジョブ登録を含む必須保存をロールバックし、成功表示しない。

有効時のニュース保存は `correction_persistence.save_news_correction()` を使う。以下を単一トランザクションで確定してから保存IDを返す。

- 既存のニュース回答・意見候補・予測・本人の最終意見・予測との差異。
- 訂正原文、source_type、selected_type、final_type、初期版・現在版とその参照。
- `value_feedback` の本人評価・自由記述と、それに基づく個別価値観・確認状態。
- RAG同期と共通価値観候補抽出の実行予定。

対話は既存の `save_dialogue_session_result()` 全体を同じ原子的な境界で囲む。後半の保存に失敗しても前半の評価・訂正・ジョブだけが残らない。本人の分類や訂正対象の検証は維持する。対話中の訂正指示・履歴への即時反映も変更しない。既存の過去訂正の再編集も、履歴と現在版を確定してから後続処理を予約する。

必須保存中はEmbeddingやRAG同期を行わない。すべての必須保存がCOMMITした後だけ、画面に保存完了を表示して次の操作へ進む。Streamlitのsession_stateに保存結果を反映するのもCOMMIT後。エラー時は入力を保持したまま既存の再試行画面へ戻る。

## 追加テーブル

`private.correction_jobs`:

- `job_id` UUID主キー、`sequence_no` 保存順序。
- `user_id`、`kind`（rag_sync / common_extract）、`request_key` の一意制約。
- 任意の `correction_id` / `revision_id`（原文はジョブへ複製しない）。訂正IDは既存の本人別訂正identityへ外部キーで関連付ける。
- `status`（pending / running / retry / succeeded / dead）、`attempts`、`available_at`。
- `lease_token`、`lease_until`、機密例外本文を含まない `last_error_code`、作成・完了日時。

`private.correction_job_leases`:

- `user_id` 主キー、現在の `lease_token`、`lease_until`。
- 同一ユーザーのジョブを複数ワーカーが同時に変更しないための所有権。

両表にRLSを有効化し、PUBLIC・anon・authenticatedの権限を取り消す。サーバー用DB接続のみが利用する。既存の表・列・検索ビューは変更しない。アプリ／ワーカーのDBロールには追加表とidentity用sequenceの必要な権限を与える必要がある。クライアントへキューやleaseを公開するポリシーは追加しない。

## ワーカーと障害復旧

`correction_worker.py` はStreamlitと別のプロセスで実行する。アプリ内の一時スレッドやsession_stateは実行予定の保存先にしない。アプリ停止後もジョブはPostgreSQLに残る。ワーカー停止中も原本の保存はでき、再開後に未完了ジョブを処理できる。

ワーカーは `FOR UPDATE SKIP LOCKED` でジョブを取得し、ユーザーleaseを確保する。同じ本人の未完了ジョブは保存順に処理し、異なるユーザーは複数ワーカーで並行して外部APIを待てる。DB書込の既存advisory lock・トランザクションは維持する。API待ちの間にDBトランザクションを保持しない。

leaseは180秒。各DB書込トランザクションの直前にジョブとユーザーleaseのtokenを検証し、所有中だけ延長する。期限切れで別ワーカーに回収された処理は、API応答が遅れて戻っても書き込めない。完了記録もtoken一致時だけ行う。強制終了したrunningは期限切れ後に回収する。

通常失敗は10秒から最大300秒までのバックオフ、最大5回。その後はdeadとして原本とジョブを保持する。最終回にクラッシュした場合も期限切れ後にdeadへ移す。本人の「後続処理を再試行する」操作はその本人のretry/deadだけをpendingへ戻す。DB接続断などでワーカープロセスが終了した場合は、運用側のプロセス管理で再起動できる。

## 二重実行と古い情報

配送はat-least-once。保存ボタンの再試行では同じ訂正IDと版のジョブを重複追加しない。同期完了後・ジョブ完了記録前のクラッシュでも、既存の固定メモリーID・内容hash・現在版CAS・同期状態によりベクトル版を二重登録しない。API応答後・DB保存前に停止した場合、API呼出自体は再発することがある。外部APIのexactly-onceは保証しない。

ワーカーはジョブ登録時の原文を再生せず、実行時の本人の現在版と確認状態をDBから読み直して既存の `ValueStore.sync()` を呼ぶ。訂正種類・Embeddingモデル・検索条件は変更しない。処理待ちの間も既存SQLとRAG境界が現在版・本人確認を検証するため、旧版や否定済み価値観を確定情報として復活させない。新しい記憶は同期完了まで検索に現れないことがある。

共通価値観候補の自動抽出も後続へ移す。既存の根拠選定・プロンプト・extraction_key・未確認状態を維持する。全候補の検証後のDB書込は一括トランザクションとし、途中クラッシュで一部候補だけが残ることを防ぐ。本人による評価・確認操作は引き続き必須保存であり、自動で確認済みへ変更しない。ニュース意見候補10件の生成や対話生成は変更しない。

## 画面と計測

保存完了と検索反映完了を分離して表示する。ログイン本人のpending/runningは処理待ち／処理中、retry/deadは未完了の警告と再試行ボタンを表示する。同期を再試行する既存ボタンも、有効時は実行予定だけを保存する。共通価値観の確認画面が保存直後の再描画で同期的にLLMを呼ばないようにした。

既存の操作合計・API回数は維持する。`correction.mandatory_save`、`deferred.enqueue` は必須保存側、`deferred.rag_sync` / `deferred.common_extract` / `deferred.claim` / `deferred.finish` は後続側。後続ジョブは別プロセスのtraceとなる。DB原本のID、ジョブtoken、発言・訂正原文、API例外本文は計測ログへ渡さない。待ち時間の実際の短縮幅は今回本番で計測していない。

## 今後の本番反映（今回は未実施）

1. 追加SQLをレビューし、明示承認後に003だけを適用する。既存表の削除・再作成は不要。
2. 同じサーバー側PG設定とGemini/Groq設定を用いるワーカーを別サービスとして準備する。
3. 単発コマンドは `python correction_worker.py --max-jobs 10`、常駐は `python correction_worker.py --serve --poll-seconds 5`。いずれも実ジョブのDB・API処理を行うので今回は実行していない。
4. 準備完了後に `CORRECTION_DEFERRED_SYNC_ENABLED=1` とし、アプリを再起動する。これは今回変更していない。
5. 戻す場合はフラグを0にして既存保存経路へ戻せる。既に予約済みのジョブは消さず、ワーカーで処理・照合してから停止する。追加表や訂正原本を削除する必要はない。

## テスト

外部APIなしの既存156件＋追加7件を実行。ローカルPostgreSQL＋pgvectorの新規14件で、両モードの必須保存、登録失敗／DDL欠損時の全体ロールバック、本人評価の保持、FIFO、プロセス相当の再接続、クラッシュ回収、失効ワーカー拒否、再試行上限、本人別再試行、完了記録前クラッシュの冪等性、訂正種類変更後の旧分類除外、複数接続の同時claim、クライアント権限制限、共通価値観候補の一括保存失敗と再試行を確認する。新規SQLは一時ローカルDBのみへ適用し、既存移行データ照合28項目も確認する。本番DDL・本番データ変更・ワーカー起動・commit・pushは行っていない。

最終結果: 単体・モック163件、ローカルDB統合44件（既存保存10件、pgvector12件、接続プール8件、outbox14件）が成功。各DB検証後の既存移行データ照合28項目も一致した。
