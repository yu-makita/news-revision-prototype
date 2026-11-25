# 訂正種類選択と保存後の再編集

## 実装内容

本人が最初に「価値観・判断基準(value)」「話し方・言葉遣い(style)」「発言内容・知識・経験(content)」を選び、その後に訂正を入力します。分類用のLLM・API呼び出しはありません。選択肢には説明を付け、最初に選んだselected_typeと保存時のfinal_typeを区別します。

入力形式も「訂正後の発言全文(replacement)」「修正指示(instruction)」で区別します。styleでは初期表示をinstructionにしますが、本人が発言全文を選ぶこともできます。修正指示は会話の実発言として置換せず、後続の通常の1発言生成の指示・注記として渡します。相手の次の発言にも内容訂正は注記として伝え、他人の話し方を自分の個性として移さないよう明示します。一括生成や話し方プロファイル本体は実装していません。

## 変更ファイル

- correction_types.py（新規）: 種類・入力形式・現在版判定、追記型の再編集、固定IDでの再試行。
- pages/correction_ui.py（新規）: 共通の種類選択欄、保存済み訂正の編集画面、旧個別価値観の関連原本表示。
- pages/dialogue_page.py: 種類と入力形式を選択して訂正。指示と実発言の表示を分離し、編集後の本人ペルソナを次の生成前に再取得。
- pages/avatar_page.py: ニュースの種類選択、valueだけの評価フロー、非valueへの旧入力の誤保存防止。
- dialogue_generator.py: valueだけを既存の構造化分析へ渡し、最新の訂正だけを通常生成に反映。分類用の生成は追加しない。
- dialogue_data_interface.py: 全種類の訂正原本を保存し、value以外を価値観評価へ渡さない。
- value_models.py: 選択種類、確定種類、入力形式、版ID、更新日時を保存。種類なしはunknown。
- value_store.py: 既存列順を保持する末尾拡張、新しい履歴シート、現在版の検索用同期。
- value_learning.py: valueだけを個別・共通価値観に利用。訂正内容や分類が変わった旧根拠の共通候補を使用停止。
- value_rag.py: Sheetsの現在版と照合して旧版・未分類を除外。styleは専用の参考指示へ分離。
- value_migration.py: 旧データはunknownで保持し、旧不明日時を推測しない。履歴シートの同期待ちも調査対象に追加。
- app.py: 保存済み訂正の編集画面を共通表示。
- tests/test_correction_types.py（新規）: 分類、再編集、旧データ保護、同期失敗、指示分離等のモックテスト。
- tests/test_value_pipeline.py: 既存回帰ケースに本人のvalue選択を明示し、unknown移行と新シート数を検証。
- VALUE_SCHEMA_V2.md: 本機能による旧データの扱いへの参照を追加。

既存database.pyの16列・8列、value_feedback.py、pinecone_client.py、PineconeインデックスとNamespace構成は今回変更していません。

## シートの追加・末尾列

### correction_evidence

従来のA～Y列(25列)はそのまま保持し、Z～AD列へ次の5列を末尾追加します。

    selected_type    final_type    updated_at    input_kind    revision_id

既存行の空欄は読み取り時にunknown（種類）、初期版ID（版）、元のcreated_at（更新時刻）として扱います。旧行へ分類を埋め戻す処理は行いません。新規行は本人選択と原文を保存します。

### individual_values

従来A～Y列を保持し、Z～AA列に次の2列を追加します。

    correction_revision_id    final_type

旧8件は削除・分類変更・再確認済み化しません。原本には残りますが、本人が分類した現在版との関連を確認できないものは価値観RAGから除外します。

### correction_revisions（新規）

保存済み訂正の種類・内容の変更を追記するシートです。A～R列を次の順に作成します。以下はA1に貼り付けられるTSVです。

    revision_id	correction_id	user_id	parent_revision_id	revision_number	selected_type	final_type	user_corrected_text	input_kind	user_final_opinion	user_reason	created_at	updated_at	confirmed_value	schema_version	pinecone_record_id	pinecone_sync_status	sync_error

初期版はcorrection_evidenceに保持し、編集した版だけをcorrection_revisionsへ追記します。元の原文・最初の分類・旧履歴を上書きしません。親版IDと版番号で履歴を照合し、異なる編集の競合・履歴分岐は安全に停止します。同じ編集の再試行は同じrevision_idを使用します。

他の既存シートの列順、特にvalue_feedbackの8列は変更しません。common_valuesのcontextsには根拠のrevision_idを追加して新しい候補だけを保存します。

## 種類ごとの扱い

| final_type | 実際の訂正の保存 | 個別価値観 | 共通価値観 | 生成時の利用 |
|---|---|---|---|---|
| value | 原文・元発言・種類・版を保存 | 既存4択評価から生成 | 現在版を根拠に使用 | 意見・判断基準の訂正 |
| style | 同様に保存 | 自動生成しない | 抽出対象外 | 本人の話し方の参考指示。実発言と区別 |
| content | 同様に保存 | 自動生成しない | 抽出対象外 | 本人の具体的な意見・事実・経験 |
| unknown | 旧原本を保持 | 使用しない | 抽出対象外 | 現在の本人特徴としては使用しない |

valueだけがニュースの既存評価画面、対話終了後の既存分析へ接続します。style/contentだけなら価値観分析APIは呼びません。保存済み訂正をvalueへ再分類した際も旧仮説は自動採用せず、チェックボックスで本人が確認した訂正原文だけを新しい個別価値観にできます。要約・一般化や自動分類は行いません。

## 保存後の再編集と検索の同期

ログイン後の「保存済み訂正の種類・内容を編集する」で本人の記録を選びます。対象に関連する旧個別価値観の原本も確認できます。分類は訂正単位なので、変更した訂正から派生した旧価値観は一括して利用対象外になります。

1. 旧原本を保持し、新しい版を履歴へ追記します。
2. 新しい版は異なる固定Pinecone IDへ同期します。既存レコードの削除や分類メタデータの上書きは行いません。
3. 新規メタデータのselected_type/final_type/input_kind/revision_id（個別価値観はcorrection_revision_id）と、Sheetsから構成した現在版を照合します。
4. 同期が失敗してもSheetsの現在版は新しい版になります。旧版は即座に検索・学習から除外し、再試行が成功するまで誤って再利用しません。新しい版が検索に現れるまで、Pineconeの反映待ちが生じることがあります。
5. その根拠を使った旧共通価値観も、種類または版が異なれば除外します。古い候補の再確認も停止し、現在版で候補を作り直して別途本人確認します。
6. 同期失敗はsync_errorと同期状態を保持し、編集画面または既存syncコマンドで復旧できます。Sheetsへの履歴追記自体が失敗した場合は現在版を変更しません。

Pineconeに古いレコードは残るため、生の検索・調査ツールでは旧版も見えます。発言生成はvalue_ragの現在版検証を必ず経由します。外部の独自検索でも、Pineconeだけの分類メタデータや検索順位を現在版の保証として扱わないでください。

本人の編集後は開始済み対話の本人ペルソナキャッシュを次の発言前に再取得します。複数端末・複数アプリプロセスで同じ訂正を同時編集する分散ロックはありません。競合した版履歴は推測で統合せず停止します。

## 移行済みP0001データ

本人申告のcorrection_evidence 5件、individual_values 8件、同期12件成功/1件スキップ、原文不明1件について、この作業では本番に接続して変更していません。

「言い方はマイルドにする」も既存の個別価値観原本に残します。自動的にstyleへ書き換えません。関連する訂正を本人が選び、styleと原文を確認して新しい版を保存することで、以後は話し方の情報として扱えます。未知の根拠や未移行レコードを推測して確認済みにする処理はありません。

## 本番反映手順（許可後に実施）

アプリ停止・原本バックアップ後、まず読み取り専用の計画を確認します。この作業では以下の本番コマンドは実行していません。

    .\venv\Scripts\python.exe value_migration.py setup --dry-run

計画は既存2シートの末尾列追加とcorrection_revisionsの新規作成です。既存列の不一致があれば停止し、列順を自動変更しません。許可後に限り次を実行できます。

    .\venv\Scripts\python.exe value_migration.py setup --apply

手動の場合は上記の位置に列を追加し、新シートのA1へTSVを貼ります。旧データの分類を埋めたり、過去の移行applyを再実行する必要はありません。新規保存にはVALUE_SCHEMA_V2_ENABLED=trueが必要です。未有効の旧保存経路で分類情報を黙って捨てることはせず、明示的なエラーにします。

準備後にアプリを再起動し、3種類の訂正・保存前の選択変更・保存後の種類と原文編集・同期再試行を確認してください。特にunknownの旧データからvalueへの昇格は、本人の選択と確認を伴って行ってください。

## テストと実行範囲

    .\venv\Scripts\python.exe -m unittest discover -s tests -p test_*.py -v

既存42件と追加25件、計67件がすべて成功しました。外部接続と分類用LLMを禁止したモックで、3種類、原文、最初と最終の選択、履歴、版競合、ユーザー分離、同期失敗、旧5件/8件の保護、指示と実発言の分離、valueだけの既存分析を検証します。旧テストには本人がvalueを選ぶケースを明示し、未分類の移行データを検索へ自動登録しない期待値へ更新しました。

本番Sheets/Pinecone変更、移行apply、commit/pushは実行していません。分類のためのLLM・API呼び出しは追加していません。ブラウザでの実画面・本番書き込みの動作確認は未実施です。


## ニュース意見選択の扱い（訂正UIとの分離）

ニュースの意見選択・確認画面には訂正種類3択と入力形式2択を表示しません。10候補と「該当する意見がない」、任意の自由記述、予測との比較、最終意見、差異分析、価値観仮説の4択評価と追加価値観を維持します。対話モードの分類付き訂正UIは変更しません。

新規ニュース意見はsource_type=news、selected_type=unknown（種類の本人選択なし）、final_type=news_opinion（ニュース意見入力経路を示すシステム上の識別値）、input_kind=replacementで保存します。news_opinionは本人の種類選択やLLMによる分類ではありません。既存の列・シート・レコードIDを使用し、新しい列やシートは追加しません。

個別価値観のconfirmation_statusは既存通りです。支持はconfirmed、本人の修正・自由記述はconfirmed_user_text、否定はrejected、判断不能はuncertainとし、確認済みだけをPineconeへ同期します。ニュース意見経路と対話のvalue訂正を共通の利用可否判定で扱い、保存・同期・RAG・共通候補抽出に同じ条件を適用します。RAGでは出典がnewsであることと現在の版・確認状態を検証します。

既存のunknownをsource_type=newsという理由だけでvalueやnews_opinionへ変更しません。旧未分類データ、対話のstyle/content、否定・未確認の仮説、旧版を自動的に利用対象へ昇格させません。既存の保存済みデータの一括変更や移行適用も行いません。

修正ファイル: pages/avatar_page.py（分類UIと分岐の除去）、correction_types.py（専用経路と共通判定）、value_models.py（出典を設定してから検証）、value_learning.py（ニュース保存と評価の接続）、value_store.py（同期対象判定）、value_rag.py（出典付きフィルタと再検証）、tests/test_correction_types.py（旧ニュース分類fixtureの更新）、tests/test_news_opinion_flow.py（新規回帰7件）。

ニュース画面関数のモックで、11選択肢と入力欄、分類なしの確認・評価・保存を検証しています。外部通信と実LLMは遮断し、本番書き込み・移行apply・commit/pushは行っていません。従来のV2用シートが準備済みなら、追加のクラウド構造変更は不要です。通常のコード反映後、意見選択だけの場合と「該当なし＋自由記述」の両方で確認してください。
