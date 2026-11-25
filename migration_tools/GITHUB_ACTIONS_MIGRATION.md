# ニュース自動取得の移行対象と切替条件

現段階はデータ移行の準備のみ。既存 `.github/workflows/daily_news.yml` と `daily_news_batch.py` の動作は変更していません。GitHub Actionsを実行・更新していません。

## 現行経路（コード確認済み）

毎日21:00 UTC（06:00 JST）のschedule、またはworkflow_dispatch
→ Python 3.11・requirements.txt
→ GOOGLE_CREDENTIALS_JSONからサービスアカウントファイル作成
→ daily_news_batch.py
→ RSS・本文取得・既存LLM要約
→ database.save_daily_news
→ Sheets daily_news（batch_dateとnews_idで同日重複をスキップ）

`--dry-run`もRSS・本文取得・LLM要約は行います。オフラインのDBテストではないため、今回実行していません。日付のデフォルトは実行ホストの時刻で、UbuntuのUTCと意図するJSTがずれる可能性があります。既存940行のbatch_dateやfetched_atは修正せず移行します。

## 次段階で追加する保存インターフェース

`save_daily_news(news_list, batch_date) -> {saved_count, skipped_count, batch_date}` と既存の返却形式を維持したSupabaseアダプターを別途実装します。保存先の既定はSheetsのままにし、明示設定でSupabaseへ切り替える順序です。RSS・要約モデル・要約済み本文を再生成するDB移行処理は設けません。

今回のapp.daily_newsには移行原本へのraw_row_id/import_batch_idが必須です。今後のRSS記事を「Sheetsから移行した行」と偽って登録せず、GitHubのrun_id/run_attempt・取得本文・要約・時刻を保存する取り込みイベントと対応FK/RPCを次段階で追加する必要があります。既存の移行原本FKを無効化して新規バッチを通しません。

DBトランザクション単位で日付とnews_idの一意性を保証し、再実行時は既存内容を上書きせずスキップまたは差分を監査します。同日の要約を変更する必要が生じた場合も、別版として扱う設計を先行させます。

## ワークフロー切替時の設定

- GitHub Environment: Supabase本番用の専用environmentと承認者を設定する。
- Secret: 専用バッチロールのDB認証情報。移行用DB所有者・service_role・ユーザープロフィールを読める広い鍵は使わない。
- Variables: 接続ホスト・ポート・DB名、保存backend、タイムゾーン。DBのTLS証明書も設定する。
- GEMINI/GROQ等の既存生成用secretは保持。Google認証はSheetsを使う経路が残る期間だけ維持する。
- `permissions: contents: read`、日次バッチ単位のconcurrencyを設定する。
- 日付はAsia/Tokyoを明示し、manual入力はYYYY-MM-DDとして検証。shellへActions入力を直接展開せず環境変数と引用済み引数で渡す。
- DB接続例外・SQLパラメータ・認証文字列をログに出さない。個人データのバックアップをActions artifactへアップロードしない。

## 切替手順

1. 今回の1,645行投入と照合を完了する。
2. 新規ニュース取り込み用の監査原本・制限付き保存RPC・アダプターを実装し、実PostgreSQLで同時保存・再実行・失敗時ロールバックを検証する。
3. 検証環境へ新規ニュースを保存し、アプリのニュース読取側も同じSupabaseを参照できることを確認する。
4. `workflow_dispatch`による検証を明示承認後に実施する。dry-runでもLLM API利用は発生する。
5. 現行バッチとアプリ書込を停止して最終差分を取り込み、読取・書込backendを揃えて切り替える。二重書込運用にしない。
6. 既存の06:00 JST scheduleを有効にして運用確認する。Google credentialの廃止は全Sheets参照をなくした後の別操作とする。

未完了: 保存アダプター・新規バッチ用監査原本/RPC・GitHub Secrets設定・本番workflow切替。これらは今回の原本投入を妨げませんが、自動取得先の切替前には必須です。
