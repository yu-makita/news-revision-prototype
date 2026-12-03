# 参加者ID確認機能

ログイン画面の補助リンクから利用する。登録プロフィールの氏名・表示名と年齢を完全一致で照合し、一意に一致した場合のみIDを表示する。自動ログインはしない。
既存の `app.participants.display_name` と `age` を利用する。前後の空白を除き、数値として保存されている年齢だけを比較する。年齢未登録・年代文字列・氏名未登録は氏名だけで開示しない。
未一致と複数一致は同じ案内になる。問い合わせ先は研究管理者。

## DBと回数制限

確認回数・待機時間の制限はない。アプリは氏名・年齢の照合SELECTのみを実行する。
SQL008で作成した `private.participant_id_recovery_limit` は履歴として残し、削除・参照・更新しない。
この機能の利用に008の適用は不要。既存プロフィール（006まで）の構成を利用する。
入力値をログ出力せず、照合画面の入力値は送信後に消し、結果もログイン画面へ戻る際に消す。
氏名と年齢は強い本人確認ではない。IDを知る人がログインできる現在の予備実験仕様は変更していない。

## 変更ファイル

- `pages/login_page.py`：メイン／サブボタンと小さな補助リンク（標準tertiaryボタン）
- `pages/participant_id_recovery_page.py`：確認フォーム・結果・ログインへの復帰
- `participant_id_recovery.py`：限定したパラメーター付きSQL、最大2件の照合、一意性判定（回数・時間制限なし）
- `app.py`：専用画面への分岐
- `migration_tools/008_participant_id_recovery.sql`：廃止済みカウンター表の過去の定義（変更・削除しない）
- `tests/test_participant_id_recovery.py`, `tests/test_pilot_login.py`：境界・画面・導線のテスト
- `migration_tools/integration/recovery_tests.py`, `migration_tools/integration/runtime_server.mjs`：隔離DBの関連検証

Chromeでの実表示・操作は未確認。GitHubへのpushは行わない。
