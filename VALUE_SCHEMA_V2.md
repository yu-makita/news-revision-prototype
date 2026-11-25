# RAG・価値観データ v2 の導入と運用

訂正種類選択の追加仕様は[CORRECTION_TYPES.md](CORRECTION_TYPES.md)を参照してください。新仕様では旧未分類データをunknownとして保持し、現在版・種類を確認できない価値観の生成利用を停止します。以下の旧ヘッダー表に対して末尾列追加と履歴シート追加が必要です。

本番Sheets/Pineconeのセットアップ・移行apply・実APIによる候補抽出は未実行です。互換性修正時にP0001の既存レコードだけでPineconeのdescribe/list/fetch/searchを読み取り専用検証しました（下記参照）。既存データと未コミットファイルは保持します。

## 変更したコード

- value_models.py: 訂正原本・個別価値観の構造、共通の評価コード、安定ID、検索用文章。
- value_store.py: 新規4シートの明示セットアップ、原本保存、同期待ち・失敗・成功の永続記録。
- value_learning.py: 個別価値観生成、ニュース原文の分離、複数根拠の共通候補抽出と独立した本人確認。
- value_rag.py: 話題別の訂正・個別価値観、本人確認済み共通プロファイルの取得。旧評価の安全な互換読み取り。
- value_migration.py: 読み取り調査、dry-run、明示apply、再同期、失敗ID・原因のJSON出力。
- database.py: 既存の16列・8列を維持し、同じ保存IDに別内容を混ぜない検証。旧評価IDも再利用。
- pinecone_client.py: インデックスとNamespaceを維持し、フィルタ・全メタデータ取得・読み取り列挙・方式検証を追加。
- value_feedback.py: 評価選択肢を新モデルと共通化。従来APIは維持。
- dialogue_data_interface.py / dialogue_generator.py: 現在の訂正→具体的意見→個別価値観→共通価値観→Big Fiveの順で利用。
- opinion_generator.py: ニュースの予測でも同じ安全なRAG境界を利用。
- pages/avatar_page.py / pages/dialogue_page.py: 評価完了時の新保存への接続。理由の未入力を許容。
- pages/value_review.py / app.py: 共通候補の独立評価、訂正完了時の抽出、同期再試行UI。
- requirements.txt: 調査済みのPinecone 10系を追加。
- tests/test_value_pipeline.py: ネットワーク接続を禁止したモックテスト。

pages/home_page.py（推薦・選択）、review_generator.py（意見整理）、LLM SDK呼び出し、Big Five、話し方プロファイル、一括対話生成は今回変更していません。

## ① 実際の訂正

correction_evidenceが追加原本です。ニュースの選択番号・選択肢、訂正の有無、本人の訂正原文、本人確認済み最終意見、元AI予測、AIの理由、最終確認理由を別項目に保持します。訂正がない選択もhas_user_correction=Falseで保存します。本人理由が未入力またはAI推定のままならuser_reasonは空欄、最終確認内容はuser_final_difference_reasonに保持します。対話では直前の発言・相手ID・msg_idを保存し、同じ発言の再訂正は最後を使用します。

## ② 個別価値観

individual_valuesは評価履歴とは別の構造化データです。feedback_idで既存8列の実際の原本ID、correction_idとevidence_idsで訂正原本に関連付けます。旧UUID4のfeedback_idも継承します。

| 評価 | confirmation_status | value_textと検索利用 |
|---|---|---|
| 合っている | confirmed | 支持されたAI仮説をそのまま使用 |
| 一部合っている | confirmed_user_text（修正なしならpending） | 本人の修正原文だけを使用 |
| 違う | rejected | AI仮説を使用しない。修正原文はuser_correctionに保持 |
| 判断できない | uncertain | 原本・状態を保存し、検索に登録しない |
| 番号0・仮説/評価空欄の自由記述 | confirmed_user_text | 本人の直接記述として使用 |
| 不明評価 | pending | 使用しない |

不明な条件はcondition_text空欄、condition_status=unspecified。AI要約・一般化は実施しません。original_confirmation_statusとgeneralization_status=not_generatedで原文の確認と将来の一般化確認を分離します。

## ③ 共通価値観

異なるcorrection_idが2件以上ある候補だけをcommon_valuesに保存します。同じ訂正の複数仮説は根拠数を増やしません。訂正原文と使用可能な個別価値観をStructured Outputsで分析し、IDと件数をPythonでも検証します。contextsは各根拠の状況をJSONで保持します。

候補はpendingから開始し、個別価値観への支持を流用しません。別の4択評価後だけconfirmed/confirmed_user_textとなり、次の対話開始時に利用します。元候補はai_value_text、本人修正後はvalue_textに分けます。拒否・判断不能はプロファイルから除外します。common_value_feedbackの履歴とlatest_feedback_idで状態を照合し、履歴だけ保存成功した場合は再試行まで使用しません。

## 追加シートとA列からの見出し

対象は既存news_revision_database。既存シートの削除・全消去・列順変更は不要です。value_feedbackの既存8列も変更しません。以下はA1に貼り付けるタブ区切り1行です。

### correction_evidence

    correction_id	user_id	source_type	session_id	news_id	msg_id	context_title	context_text	original_ai_text	user_corrected_text	user_reason	created_at	selected_opinion_id	selected_opinion_text	has_user_correction	prediction_matched	user_final_opinion	ai_difference_reason	user_final_difference_reason	previous_message	partner_id	schema_version	pinecone_record_id	pinecone_sync_status	sync_error

### individual_values

    individual_value_id	user_id	feedback_id	correction_id	source_type	context_title	context_text	ai_hypothesis	user_rating	user_correction	value_text	condition_text	evidence_ids	confirmation_status	created_at	updated_at	condition_status	value_origin	original_confirmation_status	generalized_text	generalization_status	schema_version	pinecone_record_id	pinecone_sync_status	sync_error

### common_values

    common_value_id	user_id	value_text	contexts	evidence_ids	evidence_count	confirmation_status	created_at	updated_at	ai_value_text	extraction_key	latest_feedback_id	schema_version

### common_value_feedback

    common_feedback_id	common_value_id	user_id	ai_hypothesis	user_rating	user_correction	value_text	confirmation_status	created_at	schema_version

evidence_ids・contextsはJSON文字列です。正本はvalue_store.pyのHEADERS。ヘッダー不一致の場合は停止し、自動修正しません。同期列は新原本シートだけに追加します。

## 自動・手動セットアップ（許可後）

次は本人が実行する例です。この作業では実行していません。

    .\venv\Scripts\python.exe value_migration.py setup --dry-run
    .\venv\Scripts\python.exe value_migration.py setup --apply

applyは認証アカウントに編集権限がある場合のみ使用します。存在しない新規シートを作り、空のシートに見出しを追加します。通常の画面表示や保存では自動作成しません。

手動の場合:

1. news_revision_databaseに上記4シートを指定名で追加します。
2. 対応するタブ区切り1行を各A1へ貼り付け、A列から順に入ることを確認します。
3. 既存シートがある場合は貼り付け直さず、見出しを照合します。原本と列順を変更しません。
4. 認証アカウントの権限を確認します。認証情報をコードへ記載しません。

## Pineconeの保存・検索

news-revision-memoryとnamespace=user_idを維持します。既存のupsert_records/search（統合埋め込みRecords API）を拡張します。ローカルSDKはpinecone 10.0.0でquery.filter、fields省略、list/fetchをソースで確認しました。[Pinecone公式の統合埋め込みRecords API資料](https://sdk.pinecone.io/python/how-to/integrated-records.html)も参照しています。本番設定はP0001での読み取り専用互換性検証時に照合済みです。移行apply前に、schema.fields.textがsemantic_textであること、embed.field_mapがtext列を指すこと、埋め込みモデルが一致することを検証します。schemaの存在だけでは拒否しません。Documents API専用形式や不整合・不明設定では引き続き停止します。

- 訂正: 既存memory_typeのcorrection/dialogue_correction。新IDはcorrection_evidence-v2-{user_id}-{correction_id}。
- 個別価値観: memory_type=individual_value。新IDはindividual_values-v2-{user_id}-{individual_value_id}。
- メタデータ: schema_version=2、user_id、source_type、context_title/context_text、原本ID・日時・確認状態等。
- 個別価値観はschema_versionとconfirmation_statusをフィルタし、Pythonでも本人ID・状態・本文を再検証。
- 検索本文は状況・本人の判断・条件で構成し、拒否されたAI仮説を確定価値観として登録しません。
- 共通プロファイルはSheetsから本人確認済み全件を取得。固定クエリによる旧value_feedback検索で代用しません。
- 旧value_feedbackは支持済み仮説か本人の修正原文を識別できる場合だけ話題別に利用し、不明記録は昇格させません。
- 移行は新IDへ追加し、旧レコードを削除・上書きしません。同じ根拠の新旧記録は可能な範囲で新形式を優先します。

## 調査・移行（許可後）

    .\venv\Scripts\python.exe value_migration.py audit --user-id P0001 --report audit-P0001.json
    .\venv\Scripts\python.exe value_migration.py migrate --user-id P0001 --dry-run --report plan-P0001.json
    .\venv\Scripts\python.exe value_migration.py migrate --user-id P0001 --apply --report result-P0001.json
    .\venv\Scripts\python.exe value_migration.py sync --user-id P0001 --dry-run
    .\venv\Scripts\python.exe value_migration.py sync --user-id P0001 --apply --report sync-P0001.json

既定はdry-run。auditは--applyを付けてもデータを書き換えません。dry-runはクラウドへ書き込みません。--report指定時のみローカルJSONを保存します。ユーザーを1人ずつ指定します。

Sheetsのcorrections/value_feedbackとPineconeのcorrection/dialogue_correction/value_feedbackを照合します。両方に同じ評価がある場合はSheetsを優先し、訂正ID・仮説番号で重複を防止。同じ論理キーのSheets評価が複数ある場合は末尾の行を採用し、元の履歴は消しません。根拠・原文を特定できない記録はunresolvedとしてIDと原因を報告し、確認済みにしません。不明な旧時刻は空欄です。

列挙・fetchが利用できない方式や権限では停止します。--sheets-onlyでSheetsのみの調査・移行も可能で、applyでもPinecone同期は行わずpendingとして残します。

共通候補を作る場合はmigrate --applyに--generate-commonを追加（LLM呼び出しあり）、または画面の候補更新ボタンを使用します。dry-runはLLMを呼びません。候補作成だけでは確認済みになりません。

## 有効化と画面での確認

新保存・共通候補UIは環境設定VALUE_SCHEMA_V2_ENABLED=true/1/yesで有効。初期状態は無効です。この作業では環境変数を変更していません。

許可後にシート準備・調査・必要な移行を済ませ、実行環境へVALUE_SCHEMA_V2_ENABLED=trueを設定して通常の方法でアプリを起動・再起動します。旧モードでも安全なRAG読み取りは適用されます。

1. ニュースの選択のみ/訂正ありを保存し、原文・最終意見・訂正有無を確認。
2. 4択・自由記述の個別価値観の状態と検索対象を確認。
3. 対話の同じ発言を再訂正し、最後の訂正・元発言・直前文脈・msg_idを確認。
4. 異なる訂正2件以上から共通候補を作り、根拠と適用範囲を別途4択評価。
5. 共通候補が未確認・否定・判断不能の間は次の対話に採用されないことを確認。
6. 別ユーザーで原本とNamespaceが混ざらないことを確認。

## 障害復旧と制限

Sheetsへ原本を先に保存し、pinecone_sync_status=pending/failed/synced/not_applicableとsync_errorを永続化します。Pinecone失敗をSheets保存失敗に置き換えません。sync --applyか画面の同期ボタンで復旧可能です。Pinecone成功後に状態保存が失敗しても同じIDへ再送します。

再同期はすでに作成済みのpending/failed行を復旧します。Sheetsの一部行の作成自体が失敗した場合は、元の保存ボタンを再試行するか、既存のcorrections/value_feedback原本から移行を再適用して不足行を作成してから同期します。

同じIDへ別内容を保存する場合は原本を上書きせずエラーにします。既存ニュースを別内容で再回答する場合は別の推薦セッションが必要です。既存16列・8列の保存でも内容不一致を検出します。

同一プロセスでは新シートへの書き込みをロックします。ただしSheetsに複数プロセスをまたぐ一意制約・トランザクションはありません。同じユーザーの移行・再同期・保存を複数端末/プロセスで同時実行しないでください。分散ロックは今回対象外です。大量データでは全件読み取りと候補抽出の分割が必要です。

開始済み対話のキャッシュは維持し、新しい共通評価は次の対話から反映。共通性の意味的な最終判断は本人確認で行います。

## テスト

    .\venv\Scripts\python.exe -m unittest discover -s tests -p test_value_pipeline.py -v

26件成功。ネットワーク接続は禁止、Sheets/Pinecone/LLMはモック。原文・選択保持、4択、自由記述、根拠関連、複数根拠、独立確認、否定・未確認・他人の除外、固定ID、各保存先失敗からの復旧、旧評価ID、dry-run、再移行、通常予測/対話生成の接続を検証。実画面と書き込みAPIのテストは未実行です。Pineconeの読み取り互換性検証結果は下記を参照してください。

## 本番変更前

対象スプレッドシートと権限、既存見出し、原本バックアップ、Pineconeの実方式とtext列対応、対象Namespace、dry-runの失敗内容、モデルのJSON Schema対応、同時実行の停止、有効化時期を確認してください。本作業では本番変更・移行apply・セットアップapply・commit/pushは行っていません。


## Pinecone semantic_text形式の互換性修正

旧検証がschemaの存在だけで拒否していた点を修正しました。Pinecone 10.0.0のSDKでは、legacy integrated indexの設定もschema.fieldsのsemantic_textで表され、embedはその互換ビューとして再構成されます。この形式はupsert_records/searchに対応し、list/fetchも既存レコードの取得に使用できます。[公式Records API資料](https://sdk.pinecone.io/python/how-to/integrated-records.html)、[公式SDKのAPIリファレンス](https://sdk.pinecone.io/python/reference/sync-index.html)を参照しました。

確認した設定は、news-revision-memory、embed.model=multilingual-e5-large、embed.field_map={"text":"text"}、schema.fields.text.type=semantic_text、schema.fields.text.model=multilingual-e5-large、OnDemandです。OnDemandは読み取り容量の設定であり、API方式の拒否理由にはしません。

修正対象はpinecone_client.pyの検証関数と読み取り専用プローブ、verify_pinecone_compatibility.py、検証テスト、本文書です。value_migration.pyの変換・保存・同期処理は変更していません。

schemaがない旧embed形式もモデルとマッピングを検証します。schemaだけが返るSDK10形式では唯一のsemantic_text列がtextで、モデルが明示されていることを検証します。embedも返る場合は両者の一致を必須にします。Documents API用のstring+embed/full_text_search、追加のベクトル・semantic_text列、モデル不一致、text以外へのマッピング、不明な設定は拒否します。例外の握りつぶしや無条件の検証無効化は行いません。

### 読み取り専用の実機検証結果

Namespace=P0001で実行し、list・fetch・searchがすべて成功しました。fetchで本人のtext・user_idを確認し、既存本文を使うuser_idフィルタ付き検索も成功しました。upsert_recordsは実行せず、公式仕様・実インデックス設定・インストール済みSDKの引数だけを検証しました。したがって書き込みAPIの実行成功を保証した結果ではありません。

再確認する場合は、次の専用コマンドを使用できます。このコマンドに移行や書き込み機能はありません。

    .\venv\Scripts\python.exe verify_pinecone_compatibility.py --user-id P0001

空のNamespace、既存レコードの本文や所有者を確認できない応答、searchが空、不正な設定、API例外の場合は確認済みとして扱わず停止します。レコードの本文はレポートへ出力しません。

### 回帰テスト

    .\venv\Scripts\python.exe -m unittest discover -s tests -p test_pinecone_compatibility.py -v
    .\venv\Scripts\python.exe -m unittest discover -s tests -p test_value_pipeline.py -v

追加16件と既存26件、計42件成功。SDK10の実際のIndexModelと4つのメソッドの引数も、通信なしで検証しました。既存テストは、以前のモデル省略fixtureに明示モデルを補い、検証の安全性を維持しています。移行apply、本番への書き込み・更新・削除は実行していません。
