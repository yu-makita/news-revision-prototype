# Supabase移行調査・設計書

調査日: 2026-11-24。対象: news_revision_prototype1 の現在の作業ツリー（未コミット変更を含む）。

## 1. 範囲と結論

【確認済み】本書の現行仕様はローカルコードの静的調査による。今回実施した作業はコードの読み取り、公式資料の参照、本書の新規作成だけである。アプリ、移行スクリプト、外部接続テストは実行していない。Google Sheets・Pinecone・Supabaseの読み書き、認証情報の表示、コード変更、commit・pushは行っていない。

【設計案】PostgreSQLを原本・確認状態・現在版の唯一の正本とし、Pineconeを再構築可能な検索投影として当面継続する。その後、同じ検索インターフェースの背後をpgvectorへ切り替える。原本と履歴は不変とし、現在版ポインタと検索投影を分離する。

【未確認】実シートの全ヘッダー・件数・重複・欠損・セル型、現在のPinecone内容と設定、Supabaseプロジェクト・拡張・認証設定は未取得。本書の一覧はコードが扱う11シートであり、実ファイルにコード未使用シートが存在しないことまでは保証しない。移行実装前に全シートの読み取り専用棚卸しが必要である。過去に報告されたP0001の訂正5件、個別価値観8件、同期12成功・1スキップ、原文不明1件は過去の報告であり、今回の実測件数ではない。

## 2. Sheetsアクセス経路

接続先名は news_revision_database。database.get_spreadsheet はGoogleサービスアカウントを使用する。接続情報自体は本書に記録しない。R=読取、W=書込。関数名は検索可能な参照点。

| ファイル | 関数・メソッド | 対象と処理 |
|---|---|---|
| database.py | get_spreadsheet | 接続・接続キャッシュ |
| database.py | save_user / update_user | users W、更新対象検索R |
| database.py | user_exists / generate_user_id / get_user | users R |
| database.py | save_news_history / get_seen_news_ids | news_history W / R |
| database.py | save_session | sessions W |
| database.py | get_selected_news_history / get_selected_news_ids | sessions・news_history R（後者は間接） |
| database.py | save_correction | corrections R/W、同一IDの異なる内容を拒否 |
| database.py | save_value_feedback | value_feedback R/W、論理キー既存行の再利用 |
| database.py | save_daily_news / get_daily_news / get_all_daily_news | daily_news R/W / R / R |
| dialogue_data_interface.py | get_available_partner_users | usersを直接全件R、本人除外 |
| dialogue_data_interface.py | fetch_dialogue_persona / save_dialogue_session_result | プロフィール・RAG読取 / value_feedback・v2保存の間接呼出 |
| value_store.py | setup_value_sheets | v2全5シートの存在・ヘッダーR、apply時のみ作成・末尾列追加W |
| value_store.py | ValueStore.sheet / rows | ヘッダー検証、全行取得後Pythonでuser_id抽出 |
| value_store.py | ValueStore.put / stage | 原本追加または明示mutable更新W、同期待ち状態保存 |
| value_store.py | ValueStore.sync | 訂正・版・個別価値観R、Pinecone同期結果W |
| value_learning.py | persist_learning / persist_news_learning | value_feedback R、v2訂正・個別価値観W、同期 |
| value_learning.py | collect_common_evidence / generate_common_candidates | 現在の根拠R、共通価値観候補W |
| value_learning.py | confirm_common_value / confirmed_common_values | 共通価値観評価イベント・投影W / 確認済み投影R |
| value_rag.py | fetch_value_rag | Sheetsの有効版・確認状態とPinecone候補を照合R |
| correction_types.py | effective_corrections / revise_correction | 原本・版R、改訂履歴と必要な確認済み個別価値観W |
| value_migration.py | read_optional_sheet / plan_migration / run_migration / main | 旧訂正・評価・ニュースとv2読取、apply時v2保存・同期。既存の旧→v2移行用でありSQL全量移行用ではない |

間接呼出元: pages/register_page.py（登録）、pages/login_page.py（ID存在確認）、pages/edit_profile_page.py（プロフィール）、pages/home_page.py（推薦・提示・選択）、pages/avatar_page.py（ニュース意見・評価）、pages/dialogue_page.py（対話・訂正保存）、pages/correction_ui.py（保存後編集）、pages/value_review.py（共通価値観・同期）、opinion_generator.py（プロフィール・RAG）、dialogue_generator.py（ペルソナ利用）、daily_news_batch.py（ニュースバッチ）、app.py（画面制御）。news_recommender.pyは推薦用のPinecone選択記憶も検索する。旧バックアップ版・ルートの検証スクリプトは現行画面とは分けて扱う。test_pinecone_memory.pyの登録処理やバッチのdry-runも完全なオフライン調査とは限らないため実行しない。

## 3. 現行シートと全列

旧6シートの列はdatabase.pyの位置指定書込・読取から確認した論理フィールド名。特にcorrectionsの実ヘッダー表記・別名は実機未照合。v2の5シートはvalue_store.HEADERS定義の列順である。

### 3.1 旧シート

- users（12）: user_id, created_at, age, gender, occupation, prefecture, interests, extraversion, agreeableness, conscientiousness, emotionality, creativity
- news_history（8）: user_id, news_id, shown_at, session_id, title, category, source, url
- sessions（6）: session_id, user_id, created_at, recommended_news_id, selected_news_id, none_selected
- corrections（16）: correction_id, user_id, session_id, news_id, created_at, opinion_candidates_json, ai_predicted_index, ai_predicted_opinion, user_selected_index, user_selected_opinion, correction_text, ai_generated_opinion, user_final_opinion, ai_difference_reason, user_final_difference_reason, prediction_matched
- value_feedback（8）: feedback_id, correction_id, user_id, hypothesis_index, ai_hypothesis, user_rating, user_correction, created_at
- daily_news（10）: batch_date, news_id, category, title, url, source, summary, ai_summary, published_at, fetched_at

daily_newsの10列はsave_daily_newsのA〜J書込を照合済み。

### 3.2 RAG v2

- correction_evidence（30）: correction_id, user_id, source_type, session_id, news_id, msg_id, context_title, context_text, original_ai_text, user_corrected_text, user_reason, created_at, selected_opinion_id, selected_opinion_text, has_user_correction, prediction_matched, user_final_opinion, ai_difference_reason, user_final_difference_reason, previous_message, partner_id, schema_version, pinecone_record_id, pinecone_sync_status, sync_error, selected_type, final_type, updated_at, input_kind, revision_id
- individual_values（27）: individual_value_id, user_id, feedback_id, correction_id, source_type, context_title, context_text, ai_hypothesis, user_rating, user_correction, value_text, condition_text, evidence_ids, confirmation_status, created_at, updated_at, condition_status, value_origin, original_confirmation_status, generalized_text, generalization_status, schema_version, pinecone_record_id, pinecone_sync_status, sync_error, correction_revision_id, final_type
- common_values（13）: common_value_id, user_id, value_text, contexts, evidence_ids, evidence_count, confirmation_status, created_at, updated_at, ai_value_text, extraction_key, latest_feedback_id, schema_version
- common_value_feedback（10）: common_feedback_id, common_value_id, user_id, ai_hypothesis, user_rating, user_correction, value_text, confirmation_status, created_at, schema_version
- correction_revisions（18）: revision_id, correction_id, user_id, parent_revision_id, revision_number, selected_type, final_type, user_corrected_text, input_kind, user_final_opinion, user_reason, created_at, updated_at, confirmed_value, schema_version, pinecone_record_id, pinecone_sync_status, sync_error

contexts・evidence_idsはセル内JSON。JSONの文字列表現と解析済み値を別々に保持する。既存の末尾列未追加シートにも読取互換性がある。移行時に元シートの列追加は不要。

### 3.3 IDと関連・欠損の注意

| 対象 | 現行ID・関連 | 移行上の扱い |
|---|---|---|
| ユーザー | P0001等、最大番号+1 | textのまま維持。認証UIDとは別。現方式は同時登録競合を防げない |
| ニュース | URLのSHA256先頭16桁 | URLとIDを改めて正規化・採番しない |
| 推薦セッション | S-とUUIDの先頭8桁 | 衝突監査、user_idと組み合わせる。新規内部IDは完全UUID |
| 対話セッション・発言 | dlg_とUUID、msg_1等 | 発言はsession内ID。ユーザー・session・msgの複合識別 |
| ニュース訂正 | UUID5(news-correction:uid:session:news)、旧UUIDもあり得る | 既存IDを再計算せずそのまま保存 |
| 対話訂正 | dialogue_{session_id}_{msg_id} | legacy correctionsに行がなくても有効なv2訂正 |
| 評価 | UUID5(value-feedback:uid:cid:index)、旧ID再利用 | hypothesis_index=0は本人追加。空のAI評価と同一視しない |
| v2値・改訂等 | stable_idによるJSON入力のSHA256短縮 | Unicode・空白やJSON正規化で元IDを再採番しない |
| 初期版 | initial_revision_idで実行時導出、原本revision_idが空の場合あり | 原セルは空のまま保存し、導出版を投影側に記録 |

news_historyは提示イベントであり重複が合法。sessionsも追記型で同一session_idの複数行があり得る。get_selected_news_historyはnews_idによるニュース属性対応付けなので、過去スナップショットの競合を別途監査する。daily_newsはURLを保存している。実データでURLが空の場合は他の原本との一致を確認して補助対応し、元セルは変更しない。ハッシュからの復元や架空URL生成はしない。日時はホストのnaive ISO文字列等が混在し、JSTと断定して一括UTC変換しない。

## 4. 現行の保存・版管理・検索の意味

### ニュース

pages/home_page.pyで提示ニュースをnews_historyへ保存し、選択をsessionsへ保存する。Pineconeのselection保存失敗は警告扱いで、専用永続キューはない。pages/avatar_page.pyでは10意見候補と該当なし・自由記述から、予測、本人最終意見、差異理由、価値観仮説、本人評価を扱う。旧corrections・value_feedback保存後、persist_news_learningからv2へ保存する。従来形式へのフォールバックもあるため、移行はv2だけでなく旧原本も対象にする。未確定の候補や予測途中の詳細はセッションだけの場合がある。

新ニュース原本は source_type=news、selected_type=unknown、final_type=news_opinion、input_kind=replacement。news_opinionはシステム上の処理種別で、本人が選ぶ第4の訂正種類ではない。source_type=newsとnews_opinionの組合せだけを価値観評価対象にできる。過去のunknownをニュースだからという理由でvalueやnews_opinionへ昇格させない。

### 対話・訂正

対話は1発言ずつ生成。本人がvalue/style/contentを選ぶ。styleのinstructionは話し方への指示であり、本人が話した文章として履歴へ挿入しない。replacementの発言全文と分離される。valueだけ既存の仮説生成・本人確認につながり、contentは原文RAG、styleは話し方の別枠、unknownは確認済み特徴として利用しない。分類のための追加LLMは不要であり、移行時にも使用しない。

現在、全対話の永続的なdialogue_sessions/messagesテーブルはない。messages・分析途中・同じ発言への保存前の訂正履歴は主にst.session_state内。保存時には本人の訂正付き発言を中心にv2化する。ニュースから引き継いだinitial_opinionは訂正として扱わない。既に消えた未保存対話の復元はできない。

### 現在版と価値観

effective_correctionsは初期原本から始め、correction_revisionsを物理的な追記順で親版につながるものとして適用する。単にupdated_at最大を選ぶ処理ではない。selected_typeは当初選択、final_typeは現在の確定分類。改訂は親版を指定して追記し、原本や旧個別価値観を削除しない。現在版に一致しない個別価値観は利用しない。初期版ID未保存時は実行時に導出する。

本人評価は「合っている」「一部合っている」「違う」「判断できない」。確認状態はconfirmed、confirmed_user_text、pending、rejected、uncertain等を保持する。本人修正文の有無で確定可否が異なり、否定・判断不能の原文も失わない。condition_status=unspecified、generalization_status=not_generated等を勝手に具体化しない。改訂時のconfirmed_valueによる本人確認済みvalueは、旧value_feedback行を経由せず個別価値観になる場合がある。individual_values.feedback_idの全件を旧value_feedbackへの必須FKにしてはいけない。

共通価値観は異なる訂正IDの根拠が2件以上必要。候補自体は未確認。common_value_feedbackイベントとcommon_valuesのlatest_feedback_id・根拠版を照合する。古い根拠版や未反映の評価がある場合は検索対象から外す。旧データ「言い方はマイルドにする」を自動的にstyleへ変更しない。本人の再分類後に旧版の検索適格性を失わせる。

### Pineconeの現行構造

接続はpinecone_client.py、インデックス名news-revision-memory、namespace=user_id。save_memoryはupsert_recordsを使い、_id/text/user_id/memory_typeと補助メタデータを保存する。検索はsearchのテキスト入力・top_k・filter。一覧・原本取得はlist/fetch系を使う。過去の確認ではSDK10.0.0、multilingual-e5-large、textフィールド対応のsemantic_text形式で読取互換性が確認されたが、今回は再接続していない。

| 記憶 | ID・メタデータの要点 |
|---|---|
| selection | selection-{session_id}。推薦・選択news_id、none_selected、提示タイトル、session_id |
| 旧ニュース訂正 | correction-{correction_id}。訂正・session・news・選択意見ID |
| 旧対話訂正 | dialogue_{session}_{msg}。元文・訂正文・相手・話題・種類・入力形式等 |
| 旧価値観評価 | value-feedback-{cid}-{index}等。仮説・本人評価・修正・確認情報。旧sourceとv2 source_typeは異なる |
| v2原本 | correction_evidence-v2-{uid}-{cid} |
| v2改訂 | correction_revisions-v2-{uid}-{revision_id} |
| v2個別価値観 | individual_values-v2-{uid}-{individual_value_id} |

v2はschema_version=2、版参照・分類・確認状態などの行情報を投影し、同期状態列は除く。JSON根拠は文字列化される。記憶種別はcorrection/dialogue_correction/style_correction/unclassified_correction/individual_value等。common_valuesはPineconeへの同様の投影ではなく、正本から条件付きで取得する。改訂行そのものにsource_type列がないため、同期処理の種別判定と元原本から補うメタデータに差が出る余地がある。移行時には実レコードとコードの組合せを照合し、原データを黙って書き換えない。

value_rag.fetch_value_ragはnamespaceだけに依存せずuser_id・schema_version・現在版・確認状態を再確認する。raw訂正とstyleを分離し、valueまたはnews/news_opinionの個別価値観のみを価値観枠へ入れる。古いvalue_feedbackを無条件に復活させない。推薦のselection検索は別経路である。

### 同期・失敗の現状

ValueStore.stageでSheetsに原本とpendingを保存し、syncでpending/failedの原本・改訂・個別価値観をupsert、成功後syncedへ更新する。安定IDによる同一内容再試行はできるが、クラウド間トランザクションはない。Pinecone成功後のSheets状態更新失敗、旧シート保存後のv2作成途中失敗、共通評価イベント保存後の投影更新失敗があり得る。syncだけでは未作成の個別価値観を補えない。古い版のpendingがスキップ状態で残る場合もある。STORE_LOCKはプロセス内限定で、複数インスタンスの一意性や競合防止にはならない。

## 5. Supabaseの論理スキーマ設計案

以下は未実装の設計でありDDL実行指示ではない。app=業務、private=認証対応・移行監査、rag=検索投影。privateはData APIへ公開しない。ユーザー所有エンティティの主キー・外部キーにはuser_idを含め、他人の訂正や評価への関連付けをDBでも拒否する。全表でON DELETE CASCADEを標準にせず、履歴を消す操作は今回設けない。

### 5.1 型・原本保存の共通規則

元IDはtext。新しい内部技術IDはuuid。原文・分類・確認状態・元日時・元JSONは原表現を保存し、raw_row_idで出典セルへ戻せる。日時は元フィールドをtext、解釈できた日時のみ別の*_at_utc timestamptzとtimezone_provenanceに保存する。新規イベント時刻はtimestamptz。空文字・未存在列・nullを原本層で区別する。真偽値や数値も原セルを残し、検証済みの派生列だけboolean/integerにする。列挙値は取り込み段階でtextとし、未定義値は隔離して確認する。既存未知値をCHECK制約通過のために書き換えない。

以下の「全列」は3節の当該シート全列を個別カラムとして保持する意味。原文を単一JSONだけに押し込めない。raw_row_id uuid FK、import_batch_id uuid、ingested_at timestamptzも付与する。数値解析不能行・キー重複行もprivate原本層には全件保存し、業務表へ無理に統合しない。

### 5.2 業務表とカラム

| テーブル | カラム設計・型 | PK / FK / 一意性 |
|---|---|---|
| app.participants | users全12列をtext原値、interests_raw text（元interests）、interests_parsed text[]・各スコアnumeric等は検証済み補助列 | PK user_id。既存ID維持 |
| private.participant_auth_links | user_id text, auth_user_id uuid, verified_at timestamptz, verified_by uuid | PK user_id→participants、UNIQUE auth_user_id→auth.users.id。本人対応を管理者が確認 |
| app.news_articles | news_id text, url text nullable, origin_raw_row_id uuid | PK news_id。URLの一意性は正規化衝突調査前に強制しない |
| app.daily_news | 元10列（本文等text）、batch_date_raw text、batch_date_parsed date nullable | 技術UUID PK。検証済み行はUNIQUE(batch_date_parsed,news_id)。news_id FK。日別スナップショット保持 |
| app.news_sessions | user_id text, session_id text, created_at_raw text, internal_session_id uuid | PK(user_id,session_id)、内部UUID UNIQUE。選択イベントと分離 |
| app.news_presentations | 元news_history8列、presentation_id uuid, source_ordinal bigint | UUID PK、(user_id,session_id) FK。同じ記事の再提示を禁止しない |
| app.news_selection_events | 元sessions6列、selection_event_id uuid, source_ordinal bigint | UUID PK、(user_id,session_id) FK。sessionだけでUNIQUEにしない |
| app.news_session_heads | user_id, session_id, selection_event_id uuid, lock_version bigint | PK(user_id,session_id)。同一所有者の選択イベントFK。競合した過去行の採用規則は監査後確定 |
| app.news_opinion_records | corrections全16列text原値、候補JSONの解析済みjsonb、correction_id/user_id text | PK(user_id,correction_id)。canonical訂正への対応FKは解決済み行のみ |
| app.value_feedback | 旧8列。indexの検証済みinteger補助列、その他text | PK(user_id,feedback_id)。訂正identity FK。同じ論理slotの過去競合は削除せず隔離 |
| app.correction_evidence | 全30列。根拠原文・当初分類・元同期状態を保存 | PK(user_id,correction_id)。不変原本。news/session/partner FKは実在・意味を検証して付与 |
| app.correction_revisions | 全18列。revision_number bigint補助列、confirmed_value boolean補助列 | PK(user_id,revision_id)、(user_id,correction_id) FK。元parent文字列を保持 |
| app.correction_versions | version_id uuid, user_id text, correction_id text, parent_version_id uuid nullable, runtime_revision_id text, source_kind text, source_revision_id text nullable, sequence_no bigint, effective_fields jsonb, derived_initial boolean | PK version_id、UNIQUE(user_id,correction_id,version_id)、UNIQUE(user_id,runtime_revision_id)。親・訂正FKを所有者と訂正ID込みで制約 |
| app.correction_heads | user_id,correction_id,current_version_id uuid,lock_version bigint | PK(user_id,correction_id)、(user_id,correction_id,current_version_id) FK |
| app.individual_values | 全27列。JSON原値text＋evidence_ids_parsed jsonb、resolved_version_id uuid nullable、feedback_origin text | PK(user_id,individual_value_id)、訂正FK、解決版FK。feedback_idは必ず旧評価表にあるとは限らない |
| app.individual_value_evidence | user_id,individual_value_id,correction_id,version_id uuid nullable,source_position integer | 複合PKと同一所有者の値・訂正・版FK |
| app.common_values | 全13列。contexts/evidence_ids原値text＋解析済みjsonb、件数のinteger補助列 | PK(user_id,common_value_id)。元の候補・投影を移行保存 |
| app.common_value_feedback | 全10列、event_ordinal bigint | PK(user_id,common_feedback_id)、共通価値観FK。不変イベント |
| app.common_value_heads | user_id,common_value_id,latest_feedback_id text nullable,lock_version bigint | PK(user_id,common_value_id)。本人の当該候補に属する評価への複合FK |
| app.common_value_evidence | user_id,common_value_id,correction_id,version_id uuid nullable,context_title text,context_text text,source_position integer | 複合PK、共通価値観・訂正・版の所有者込みFK。元contextsも別途維持 |
| app.avatar_sharing_grants | grant_id uuid,owner_user_id text,viewer_user_id text,scope jsonb,granted_at/revoked_at timestamptz | UUID PK、双方participants FK。同意範囲と失効を明示 |

correction_evidenceが存在しない旧訂正には、元IDを収容するapp.correction_identities(user_id text,correction_id text,source_kind text,raw_row_id uuid)を設ける。PKは(user_id,correction_id)。evidence・旧意見・評価はこのidentityを参照する。架空の訂正本文を作ってFKを成立させない。原本不明はidentityと隔離理由だけで保持し、学習へ入れない。過去の異なる本文が同一キーに衝突した場合は全原本を残して要確認とし、片方を自動採用しない。

将来、app.dialogue_sessions(user_id,session_id,partner_id,topic_type,topic,started_at,ended_at)、app.dialogue_messages(user_id,session_id,msg_id,speaker_id,turn_index,content,created_at)、app.dialogue_correction_events(event_id uuid,user_id,session_id,msg_id,original_text,selected_type,input_kind,corrected_text,created_at)を追加する。セッションPK=(user_id,session_id)、発言PK=(user_id,session_id,msg_id)、イベントはUUID PKと発言FK。これは今後の保存欠落防止であり、移行だけで旧対話全文を生成しない。共有された相手の発言もセッション所有者の閲覧範囲で扱い、相手の全データ閲覧権に広げない。

### 5.3 取り込み監査・検索投影

| テーブル | 主なカラムと制約 |
|---|---|
| private.migration_batches | batch_id uuid PK,source_snapshot_id text UNIQUE,captured_at timestamptz,manifest_hash text,status text,report jsonb |
| private.migration_raw_rows | raw_row_id uuid PK,batch_id FK,spreadsheet_ref text,sheet_name text,row_number bigint,headers jsonb,raw_cells jsonb,formatted_cells jsonb,formula_cells jsonb,row_hash text。UNIQUE(batch_id,sheet_name,row_number)。行順・空欄・追加列も保存 |
| private.migration_issues | issue_id uuid PK,raw_row_id FK,kind text,details jsonb,resolution_status text。認証情報を含めない |
| rag.documents | document_id uuid PK,user_id text,source_kind text,source_id text,version_id uuid nullable,memory_type text,text_content text,content_hash text,renderer_version text,legacy_record_id text,legacy_namespace text,metadata jsonb,desired_generation bigint。元Pinecone本文・メタデータのスナップショットも別保存 |
| rag.outbox | event_id uuid PK,user_id,document_id FK,backend text,generation bigint,payload_hash text,status text,attempts integer,next_attempt_at timestamptz,lease_until timestamptz,last_error text。UNIQUE(backend,document_id,generation) |
| rag.sync_receipts | backend,document_id,generation,content_hash,synced_at,error。PK(backend,document_id,generation) |
| rag.embedding_profiles | profile_id uuid PK,provider,model,model_revision,dimensions integer,query_task,document_task,prefixes,pooling,normalization,distance,tokenizer_version,truncation_policy,renderer_version（text/jsonb）。設定hash UNIQUE |
| rag.embeddings_e5 | user_id text,document_id uuid FK,profile_id uuid FK,content_hash text,embedding vector(1024),created_at timestamptz。PK(document_id,profile_id)。他次元は別の型付き表・パーティションで管理 |

検索適格性はcorrection_headsと確認状態・根拠版から計算する。is_activeだけや同期成功フラグだけを信頼しない。業務更新・履歴追加・現在版更新・outbox追加を同一DBトランザクションにする。ワーカーはSKIP LOCKEDまたはリースで取得し、バックオフ・回数・エラーを永続化する。原文入りエラーはログへ不用意に露出しない。

## 6. 制約・INDEX・現在版の更新

### 制約とINDEX

1. 所有データは全てuser_id NOT NULL。主キー・UNIQUEは5節のとおり。FKの参照先にも対応する複合UNIQUEを作り、全ての子表で所有者が一致することを保証する。historical欠損をNOT NULLやFKに合わせて捏造しない。隔離件数ゼロまたは明示承認済みになるまで本切替しない。
2. 旧value_feedbackの(user_id,correction_id,hypothesis_index)は現行の論理同一性。全量監査で重複がない場合にUNIQUE化する。重複がある場合は原本保持と競合解決を先行し、新規受付は同じ論理slotへの異内容を拒否するRPCに限定する。source rowを識別するraw_row_idも取り込み対象業務表ではUNIQUEにして同じスナップショット再実行を冪等化する。
3. B-tree: 全所有者FKの先頭列(user_id,参照ID)、news_presentations(user_id,session_id,source_ordinal)、news_selection_events(user_id,session_id,source_ordinal)、daily_news(batch_date_parsed,category)、correction_evidence(user_id,source_type)、correction_versions(user_id,correction_id,sequence_no)、individual_values(user_id,correction_id,resolved_version_id,confirmation_status)、共通根拠(user_id,correction_id,version_id)。
4. FKだけではPostgreSQLの参照元INDEXは自動作成されないため、実行計画で上記を検証する。outboxは(status,next_attempt_at)のpending/retry部分INDEX、処理中リース期限INDEXを設ける。広いJSON GINは実クエリが必要な列だけに限定する。
5. 日付別ニュースと提示イベントを同一化しない。news_idは記事identityで、日別要約・タイトル・提示時属性を上書きしない。none_selected、空の選択ID、明示noneは元の表現を保持し、アダプターで従来UIに返す。

### 訂正・共通価値観更新のトランザクション

保存後編集は、認証本人を確定→headを行ロック→expected_revision_idと照合→不変revision追加→version投影作成→headをCAS更新→関連RAG outbox追加、を一括実行する。競合は409相当で再読み込みを促し、他の編集を黙って上書きしない。同一リクエストID・同一本文の再試行は同じ結果、同一IDの異なる本文はエラー。旧原本・旧版・旧個別価値観・旧Pineconeは消さない。

初回移行では物理行順とparent_revision_idから現行effective_corrections相当のチェーンを再現し、導出初期版をcorrection_versionsに作る。元revision_id・parent空欄は保持する。孤立・分岐・版番号矛盾はレポートして保留。将来の編集はUNIQUE(user_id,correction_id,parent_version_id)等で単線化できるが、過去の分岐原本を捨てて制約に合わせない。

有効ビューは原本＋heads＋versionsを結合し、個別価値観は現訂正版と確認状態、共通価値観は最新評価headと全根拠の現版一致・利用可能分類・異なる訂正2件以上を確認する。style/contentへの変更時には旧value由来の値を即座に除外する。style instructionを発言全文として返さない。ニュースnews_opinionは専用互換条件で使い、unknown一般へ条件を拡張しない。

共通価値観の評価イベント追加とhead更新も同一トランザクション。元の確認状態・user_rating・condition_status等は勝手に再評価せず、現在利用できるかという派生判定を別に置く。ローカルなペルソナキャッシュも版generationに紐付け、編集後の次発言から再読込する。

## 7. 認証・RLS・ユーザー分離

【現行】login_pageは参加者IDの存在確認をしてsession_stateへ格納する。パスワード・OTP・OAuthによる本人認証ではない。get_available_partner_usersはユーザー一覧を読み、相手のプロフィールを得られ、対話ペルソナは相手namespaceの記憶もバックエンド権限で検索できる。Python内user_idフィルターやownerガードはDBレベルのアクセス制御ではない。

【設計案】Supabase Auth（招待またはメールOTP等、実際の研究運用で選定）を導入する。P0001等は研究IDとして維持し、Auth UUIDとの対応をprivate.participant_auth_linksで1対1管理する。既存IDを入力できた人へ自動で所有権を付与しない。旧アカウントに移行できるパスワードは存在しないため、本人確認済み招待の手順が必要。未対応ユーザーは読書不可とする。

全所有表と検索表でRLS有効化。authenticatedだけに必要権限を与え、例示ポリシーは auth.uid() IS NOT NULL AND user_id = private.current_participant_id()。INSERT/UPDATEではWITH CHECKも付ける。この関数は認証UIDから本人IDだけを返し、呼び出し側の任意IDを受け取らない。権限が必要なら最小限のSECURITY DEFINER、固定search_path、認証ロール限定EXECUTEとする。一般ビューと検索RPCはSECURITY INVOKERを基本にし、APIで任意user_idを指定しても他人へ横断できないようにする。[Supabase RLS公式資料](https://supabase.com/docs/guides/database/postgres/row-level-security)

不変原本・版・確認状態・head・outboxへの直接更新はクライアントへ許可しない。所有者確認付きの保存RPCだけで遷移させる。偽のconfirmedや他人の親版を渡しても拒否する。セッションのローカル値だけを信頼せず、検証済みJWTまたはAuthサーバーのget_userで本人を確定する。ユーザー別クライアント/JWTを全ユーザー共有のcache_resourceに保持しない。[get_user公式資料](https://supabase.com/docs/reference/python/auth-getuser)

service_role等のRLSを迂回する鍵はブラウザーへ出さず、通常画面の全操作に使わない。専用移行・同期ワーカーだけに限定し、所有者の指定と操作監査を必須にする。研究者の横断参照は別管理ロール・監査対象とし、一般参加者へ付与しない。参加者の原文が入るraw_rowsと隔離レポートにも同じ機密性を適用する。

対話相手の列挙は同意済みの最小プロフィールだけを返すdirectoryに変更する設計。avatar_sharing_grantsで許可された相手・目的・プロフィール範囲だけを、安全な専用RPC/サーバー経路で使う。相手のraw訂正全件SELECTやnamespace自由指定を認めない。共有RPCをSECURITY DEFINERにする場合はviewer本人と有効grantを内部検証し、固定search_pathと実行権を制限する。同意撤回時はキャッシュも失効。過去の生成文から既に見た情報を回収することはできない。どの項目を共有可能にするかは移行前の運用決定事項である。

## 8. 欠損なく移行する手順

以下の外部読取・DB作成・投入・切替はすべて今後の許可後に行う作業であり、今回実施していない。

1. 対象コミット＋作業ツリー、依存バージョン、現行設定項目名を記録する。秘密値は記録しない。全ワークシート・ヘッダー・非空末尾列・セル数・ユーザー集合を読み取り棚卸しする。コードにないシートも対象に追加する。
2. 認証対応・共有同意、旧日時のタイムゾーン、競合解決責任者、保留データの扱い、利用可能なバックアップを決定する。Supabase拡張バージョン・リージョン・接続方式・容量・バックアップ機能は実環境で確認する。
3. 専用の移行ツールとRepositoryインターフェースを別途実装する。現行database/ValueStoreの戻り値・例外・冪等性を契約にする。最初はSheets実装をそのまま背後で使い、Supabase実装をモックと検証DBで確認する。既存value_migration.pyを全量SQL移行用に流用してAI抽出・再確認を走らせない。
4. 全Sheetsの物理行順付き原本スナップショット、Pineconeの全namespace・全ID・本文・メタデータを読取exportする。取得可能ならベクトル値とモデル設定も記録する。listページ・fetch失敗や欠落を明示し、再試行してmanifestを確定する。スプレッドシートはformatted/raw/formulaを区別する。formulaは評価値だけで失わない。秘密情報入り設定をexportしない。
5. 活動中のSheetsは一括export中に変わり得る。最終snapshotでは全Streamlit書込・日次バッチ・編集・同期を停止し、進行中セッションを完了または本人同意の安全な状態にする。session_stateだけのデータは終了で消えるためDB exportに含まれないことを説明する。停止前後のmanifestと件数を比較し、同一時点の整合性を確定する。
6. 新DBのprivate原本層へ全行を取り込む。まずparticipants/identity/ニュース、次にセッションと提示・選択、訂正と評価、履歴と版、個別値、共通候補と評価・根拠、検索投影の順。循環するhead参照はイベントとversion投入後に設定する。元IDを維持し、内部技術IDとの対応表を保存する。
7. 重複・不正JSON・未知分類・参照不明・空原文・分岐は原本保存済みの隔離表で保留。自動的なlast-wins、削除、AI分類、value推定、確認昇格、再抽出をしない。既存旧形式の記録を捨てず、v2と同じ事象かをID・原文で照合する。
8. 読取専用の影比較で画面に返す従来形式、現在版、RAG対象集合を比較する。この段階でPineconeの再upsertや新規Embeddingを不要に行わない。欠損・競合を承認手順で解消し、許容残件を具体的に記録する。
9. 小範囲カナリア（例P0001）からSupabase正本＋既存Pinecone検索に切替する。認証/RLS検証後に拡大する。Sheetsは停止した原本バックアップとし、アプリのGoogle認証・gspread依存は全参照経路を置換した段階で外す。未実装のDATA_BACKEND/RAG_BACKEND切替フラグは今後の設計案である。二重書込みを正本運用にしない。

## 9. 照合と受入条件

| 検証 | 比較方法・合格条件 |
|---|---|
| 件数 | シート全体・user_id別・分類別・確認状態別・版別・namespace/memory_type別。原本行数=業務取込に対応する行数＋重複保全・隔離行数。提示イベントの重複も件数に含む |
| 原文 | rawセルと移行元同一のUTF-8直列化ルールによるSHA256、個別IDごとの元AI文・本人文・理由・候補JSONを完全比較。trim、NFKC、改行変更前の値を比較 |
| ID | 元ID集合の差集合が空、旧→新技術ID対応が一意。省略IDの衝突、別ユーザー同一IDを検出 |
| 関連 | 参照先欠損・別所有者FK・ニュース/session/msg対応・評価index・根拠リスト全要素と順序を照合 |
| 版 | 物理順＋親チェーンで現行effective_correctionsと同一の現在版。元selected_type固定、final_typeと本文・入力形式一致 |
| 状態 | rating・confirmation_status・original_confirmation_status・条件/一般化状態の完全一致。保留をconfirmedへ昇格しない |
| RAG | 同じ候補集合に同じ認可/現在版判定を適用。style混入なし、contentから価値観生成なし、unknown除外、news_opinion利用、旧分類の除外 |
| 認可 | 未ログイン拒否、AからBの読取/更新/FK付替え拒否、JWT偽装拒否、共有なし相手検索拒否、失効後拒否。API・直接SQL・RPCそれぞれで検証 |
| 再試行 | 同一保存2回、異内容同一ID、同時編集、原本成功後障害、Pinecone成功後receipt失敗、ワーカー重複配送、古い配送を模擬。重複イベント・古い版復活なし |
| 機能 | 登録/プロフィール/ニュース表示選択/10意見＋該当なし/自由記述/予測差異/仮説評価/1発言生成/3種訂正/再編集/共通評価をモック回帰 |

Embedding変更後の検索順位は完全一致を必須にせず、日本語の固定評価セットでRecall@k・必要根拠到達率・遅延・コストを比較する。ただし他人の情報・旧版・未確認価値観の返却は0件を必須とする。本書作成ではテストを実行しておらず、既存テスト件数や合格を新たに断定しない。

## 10. Pinecone継続期間の設計

Supabaseを正本とし、Pineconeのnamespace=user_idと既存record IDは維持する。移行直後は既存ベクトルをそのまま検索し、ヒットをSQLの所有者・現訂正版・分類・確認状態で検証する。未知の古いヒットは確認済み記憶へ昇格させない。本人訂正の即時反映はSQLの現在版と対話内コンテキストで行い、Pinecone同期遅延によって古い特徴を有効扱いしない。

新規データはドメイン保存とoutboxを同一トランザクションで記録し、非同期にupsertする。Pinecone失敗でも原文はSQLに残る。画面は「原本保存済み・検索同期待ち」を区別できるようにする。旧pinecone_sync_status/sync_errorは移行時原値として保持し、新運用の状態はoutbox/receiptsを正本にする。

ワーカーは配送直前にdesired_generationと現在版を検証する。成功後にreceiptを記録し、同一ID同一内容再送に耐える。PineconeとSQLの分散トランザクションは作れないため、配送後に古くなっても検索時のSQL検証で排除する。選択記憶など同一外部IDを更新する投影は文書単位の直列化・世代管理を行い、古いイベントの後着を防ぐ。旧原本・旧版のPineconeレコードを削除して整合性を作らない。

Supabase導入直後はcurrent-headと照合できない旧selectionについても元セッションの選択イベントと対応監査する。raw訂正・個別価値観だけでなく推薦selection検索もRepository切替の対象である。Pinecone側にしかない本文は隔離原本として全件保存し、関係を確定するまで破棄しない。

## 11. 最終pgvector移行

### モデル候補と選定

| 候補 | 仕様と評価方針 |
|---|---|
| intfloat/multilingual-e5-large | 1024次元。現Pineconeのモデル名に近い候補。モデルカードのquery/passage prefix・pooling・正規化・長さ制限を固定する。同名でもPineconeホスト版と同一ベクトルになるとは断定しない。[公式モデルカード](https://huggingface.co/intfloat/multilingual-e5-large) |
| BAAI/bge-m3 | dense 1024次元、長文・多言語の候補。今回はdenseを評価し、sparse/multi-vector統合は別変更とする。日本語訂正・短い話し方指示と文脈を含む価値観で検証する。[公式モデルカード](https://huggingface.co/BAAI/bge-m3) |
| gemini-embedding-001 | テキスト用の外部API候補。利用時の提供状態・出力次元・task_type・料金を公式仕様で再確認する。既存Gemini生成APIとの接続共通化の余地があるが、移行のためだけに即採用しない。[Google公式Embedding資料](https://ai.google.dev/gemini-api/docs/embeddings) |

まずe5系を比較基準にし、自己ホストの運用負担、外部送信範囲、日本語精度、再Embedding費用、長文切り詰め率から決める。分類や既存原文の再生成にLLMを使わない。provider/modelの名前だけでなくモデルリビジョン・次元・入力レンダラー・prefix・正規化をembedding_profilesで固定する。異なる世代のqueryとdocumentベクトルを混ぜない。

### 検索と段階切替

1. Supabaseのpgvector拡張バージョンと権限を確認する。原本から同じレンダラーでrag.documentsを構成し、内容hashが変わった文書だけ対象モデル世代へ埋め込む。旧ベクトルは原本スナップショットとして保全する。Pineconeから値を取得できても、同じqueryベクトル生成を再現できなければ混用しない。
2. 小規模ではまず所有者・分類・現在版条件付きの厳密距離検索を比較基準にする。ベクトル距離はcosine等をモデルと合わせ、例としてvector_cosine_opsを使用する。値・原文・style・selectionは用途フィルターで分離する。
3. 規模に応じてHNSWを導入する。pgvectorには型ごとのインデックス次元制約があり、vectorのHNSWは2000次元まで、halfvecは4000次元までが公式記載の基準。1024次元候補はvectorで収まる。大きい次元のモデルを使う際は対応するhalfvecや公式の縮約出力を別プロファイルとして評価し、単純切り落としで済ませない。[Supabase HNSW資料](https://supabase.com/docs/guides/ai/vector-indexes/hnsw-indexes)
4. ANNでは所有者等のフィルタリングにより候補数不足が起き得る。対応版でiterative scan、探索数調整、必要時の厳密検索を使う。対応版かは導入環境で確認する。認可と現在版判定を同じSQL/RPC内で適用し、アプリのtop_k後フィルタだけを安全境界にしない。[pgvector公式README](https://github.com/pgvector/pgvector)
5. 読取の影比較、カナリア、全ユーザー切替の順とし、LLM生成や本人評価は二重実行しない。ベクトルbackendの切戻し先としてPineconeを一定期間保持する。新旧両方へoutboxを流す期間は正本SQLからの検索投影として運用する。品質・同期・復旧を確認してから別途許可を得てPinecone停止を判断する。今回は削除しない。

## 12. ロールバック

| 障害時点 | 戻し方 |
|---|---|
| Supabaseへの本番受付開始前 | 元Sheets・Pineconeは未変更なので、旧アプリ構成のまま継続。試験DBを正本にしない。失敗取込はbatch_idとmanifestで識別し、別バッチとして再検証 |
| 切替直後、SQL新規書込なし | 書込停止状態で切替フラグを旧読取へ戻せる。認証の安全性は維持し、IDだけの旧ログインへ無条件に戻さない |
| SQL新規書込あり | 単純にSheetsへ戻すと新訂正・版・評価を失う。まず受付停止・SQLバックアップ・outbox保全。アプリだけ旧リリースへ戻す場合も互換Repository経由でSQL正本を維持する |
| どうしてもSheets正本へ戻す場合 | 切替後イベント差分を原本・全版・状態付きで抽出、旧形式で表せない項目は別履歴として保持する逆移行を設計・照合し、別途書込許可後に実施する。二重稼働や無検証の逆上書きは禁止 |
| pgvector品質・障害 | RAG_BACKENDの設計上の切替をPineconeへ戻す。Pinecone追従状況とSQL現在版検証を確認してから再開。DB原本・認証・履歴はSQLのまま |

切替前後のDBダンプ、復旧手順、復旧時間・許容損失目標を定義し、検証環境で復元する。利用プランごとのバックアップ/PITRの実際の提供条件は導入時に確認する。バックアップの存在だけで復旧可能と判断しない。[Supabaseバックアップ公式資料](https://supabase.com/docs/guides/platform/backups)

## 13. 実装順序と承認ゲート

1. 今回: 静的調査・本書。完了条件はコード動作・クラウド原本を変更していないこと。
2. 読取棚卸し: 別途許可された接続だけで全シート・namespace・参照・件数を取得し、本書の未確認事項を解消。認証対応・共有範囲・時間解釈を決定。
3. ローカル実装: Repository契約、Supabase DDL草案、認証/RLS、SQLトランザクション、改訂CAS、outbox、移行/照合ツールとモック・ローカルDBテスト。既存UIや1発言ずつの生成を変えない。
4. 検証環境: 許可を得てスキーマを作成し、匿名化したデータと許可された原本コピーでRLS・同時編集・障害・復元を検証。全文・分類・状態を再抽出しない。
5. 本番コピー: 本番DB書込の明示許可後、凍結snapshotから取り込み、件数・hash・関連・現在版・RAG適格集合を照合。未解決事項を承認するまで切替しない。
6. 認証付きDB切替: Supabase正本＋Pinecone、最小カナリアから段階拡大。Sheetsへの書込を止め、対応する読取も全て置換。
7. ベクトル切替: モデル決定→新世代Embedding→pgvector影比較→カナリア→全面切替。
8. 安定運用: 復旧訓練・運用監視後、旧サービス停止・資格情報失効等を別途判断。原本削除は本計画の実行に含めない。

## 14. 確認済みと残課題の整理

確認済み: コードで使う11シートと列順、Sheets直接アクセス箇所、ニュース・対話訂正の分類差、親チェーンによる現在版、確認状態条件、Pinecone namespace/IDと検索後照合、分散同期の非原子性、ID存在確認だけの現認証、対話全文が永続化されない範囲。

設計案: PostgreSQLの不変原本＋イベント＋現在版head、所有者込みFK、Supabase Auth対応とRLS、同意に基づく相手参照、原本exportと全量照合、transactional outbox、Pinecone継続、モデル世代別pgvector、書込後差分を失わない切戻し。

残課題: 実シートの全ヘッダーと未使用シート、現件数とセル型、重複や不明関連、実Pinecone全量とモデル設定、Supabase実環境、本人招待方法、共有同意範囲、旧日時のzone、許容隔離件数、保持期間、復旧目標。現在未取得の事実を推測で確定せず、次段階の読取調査で埋める。

## 15. ソース確認用索引

本書は以下の現行作業ツリーを主な根拠とする。行番号は今後の編集で変わり得るため関数名と併記する。

- database.py: get_spreadsheet（18行付近）、各save/get関数、save_daily_news（506行付近、URLを含む10列）。
- value_store.py: HEADERS / LEGACY_HEADERS、setup_value_sheets、ValueStore.rows / put / stage / sync。
- correction_types.py: correction_type / allows_value_feedback / initial_revision_id / effective_corrections / is_current_record / revise_correction。
- value_models.py: stable_id、個別価値観の構築、rating/確認状態、searchable_text。
- value_learning.py: persist_learning / persist_news_learning / collect_common_evidence / generate_common_candidates / confirm_common_value / confirmed_common_values。
- value_rag.py: own_hits / legacy_value_text / fetch_value_rag。
- pinecone_client.py: save_memory / search_memories / iter_memory_records / inspect_index_configuration / validate_integrated_index_configuration / verify_records_api_compatibility。
- value_migration.py: read_optional_sheet / plan_migration / run_migration / main。
- dialogue_data_interface.py / dialogue_generator.py: 対話相手列挙、ペルソナ、訂正分析・保存、1発言生成。
- pages/home_page.py / avatar_page.py / dialogue_page.py / correction_ui.py / value_review.py: ニュース選択、意見確定、対話、再編集、共通評価。
- pages/login_page.py / register_page.py / edit_profile_page.py、app.py: IDログインと画面状態、登録・編集。
- news_fetcher.py / daily_news_batch.py / news_recommender.py / opinion_generator.py / review_generator.py: ニュースID、バッチ、推薦、予測、差異整理。

公式資料は各設計項目に直接リンクした。仕様・モデル提供状況・拡張制約は実装時に再確認する。
