# アプリ用DB接続プール

## 確認した原因

`database.get_spreadsheet()` は呼出ごとに `PostgresDatabase()` を作る。従来の `PostgresDatabase.connection()` は、同じContextVar内の入れ子なら接続を共有するが、最外のDB操作終了時に `with connect_application()` が物理接続を閉じていた。このため別々のDB読み取り・保存・同期は同じStreamlit操作内でも再接続した。アプリ内に接続プールはなかった。Supabase側の接続先にpoolerがあっても、アプリからその接続先への接続確立は繰り返される。

`pgvector_memory.py` はEmbedding前の確認とEmbedding後の検索・書込で接続を分けている。これにより外部API待ちの間にDB接続を保持せず、保存時には現在版を再確認する。今回この区切り・確認クエリ・処理順序は変更していない。

## 実装

新しい `postgres_pool.py` が公式 `psycopg_pool` の同期 `ConnectionPool` をプロセス内で共有する。各 `PostgresDatabase()` インスタンスは同じプールから借りる。Streamlitの再実行で単一接続をユーザー間共有する実装や、読み取り結果をキャッシュする実装ではない。接続は同時に1つの利用者へだけ貸し出し、既存のContextVarによる入れ子の再利用は維持する。

既存のDB設定と `verify-full` の検証を共通利用し、TLSを弱めない。ユーザー・接続先・パスワードなどの設定が変われば新しいプールへ切り替え、古いプールは閉じる。生の設定やプールの例外本文はログに出さない。

既定値:

| 項目 | 値 |
| --- | --- |
| 最小接続数 | 0（未使用時に本番へ接続しない） |
| 最大接続数 | 4 / プロセス |
| 貸出待機上限 | 15秒 |
| 待機要求上限 | 32 |
| 未使用時の縮小 | 約300秒 |
| 接続の最大寿命 | 約1800秒 |
| バックグラウンド再接続試行期間 | 10秒 |
| 物理接続のconnect_timeout | 既存設定を維持（省略時15秒） |

`APP_DB_POOL_MAX_SIZE`（1～16）、`APP_DB_POOL_TIMEOUT`（秒、1～60）、`APP_DB_POOL_MAX_WAITING`（1～128）はプロセスの環境変数で調整できる。複数プロセスで起動する場合は最大接続数がプロセス数に応じて増える。貸出タイムアウトはプール待機の制限であり、すべてのSQL処理を15秒で打ち切る仕様にはしていない。

新しい依存 `psycopg_pool>=3.3,<4` を `requirements.txt` に追加した。検証環境では3.3.3を使用。

## 確実な保存と分離

- 成功時のcommit、例外時のrollback、入れ子のsavepoint、advisory lockは既存通り。`pool.connection()` の終了処理を `ExitStack` で必ず実行し、Streamlit再描画やBaseExceptionでも返却する。
- 返却時には `DISCARD ALL` を実行し、role、JWT用GUC、設定、一時表などを消してから再貸出する。row_factoryやPython側のトランザクション属性も既定値へ戻す。リセットに失敗した接続はSDKが破棄する。
- server側のprepared statement状態とずれないよう、プール接続では `prepare_threshold=None` を指定する。
- 破損・閉鎖された接続を除外し、30秒以上未使用の接続は貸出前に通信確認する。短い間隔の再取得で毎回pingを追加しない。
- 貸出待機数・待機時間を有限にする。SQL書込やcommit失敗を自動再送しない。保存結果が不明なら既存の固定ID・再試行方式を使う。
- プロセス終了時にプールを閉じる。使用中の接続は返却時に閉じる。
- 明示的な `connect_fn` を指定した移行、日次バッチ、既存の注入テストは従来の接続管理を維持する。

Supabaseの表・保存済みデータ・RAG検索条件・Embedding・訂正の現在版判定・価値観の確認状態は変更していない。

## 改善前後の計測

従来の `db.connect` は物理接続の確立を引き続き計測する。プールではバックグラウンドワーカーが接続を作るため、このイベントは操作のtraceと別に出ることがある。

操作内では `db.pool_acquire`（設定確認と貸出待ち）、`db.context_reuse`（同じ操作内の既存接続利用）を計測する。返却後のリセットは `db.pool_reset`、未使用接続の確認は `db.pool_healthcheck`。

全spanと操作合計の `db_connection_counts` に以下を累積する。

- `new`: 新規物理接続の最初の成功した貸出。接続失敗の試行数ではない。
- `pooled`: 既存物理接続の再貸出。
- `context`: 同じ操作内で既に借りている接続を再利用。

既存のAPI回数・時間は維持する。`performance_report.py` は従来ログも読み取り、操作別に `db_connection_counts`、`db_pool_acquire_seconds`、`db_legacy_connect_seconds` を追加する。旧ログの接続区分はnull（不明）として扱う。

比較時は同じ操作の合計時間とDB貸出時間を比較し、物理接続作成回数と貸出回数を混同しない。初回利用や接続期限切れの直後は接続確立が必要。今回本番操作の時間は再計測していないため、提示された16.32秒などからの実際の短縮幅は未確定。

## 検証

- 既存148件＋追加8件のテストが成功。
- 実psycopg_pool＋一時ローカルPostgreSQLの8件が成功。12回の取得で物理接続1回・再貸出11回を確認。最大1接続の試験設定で確認した値であり、本番の最大4接続・同時利用時の接続数を保証する数字ではない。
- 同時ユーザーの待機と分離、入れ子の再利用、SQL失敗時のrollback、role/JWT/一時表の除去、キャンセル時返却、閉鎖接続の置換、貸出タイムアウトを検証。
- 既存のアプリ保存とpgvector統合テスト、および既存移行データ照合も再実行。本番DBへは接続せず、表変更・データ変更・commit・pushは行わない。

仕様参照: [Psycopg connection pools](https://www.psycopg.org/psycopg3/docs/advanced/pool.html)、[ConnectionPool API](https://www.psycopg.org/psycopg3/docs/api/pool.html)。
