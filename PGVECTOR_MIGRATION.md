# Pinecone → PostgreSQL/pgvector 実装・移行手順

2026-11-24。本番SupabaseのDDL・データ投入・切替は未実行。既存Pineconeへの変更・削除も行っていない。

## 確認した現状

- pinecone_client.pyのsave_memoryはupsert_records、search_memoriesはテキスト入力のsearchを使用していた。アプリ呼出元はニュース選択、意見記録、対話訂正、value_feedback、ValueStore.sync、推薦・価値観RAG。
- コードの既定namespaceはuser_id。指定された共有namespace `user-memories` と差がある。
- 読取専用実機確認ではnews-revision-memoryに**66件・6namespace（うち1つ空）・1024次元**。user-memoriesは存在しなかった。モデルはmultilingual-e5-large。ユーザーIDをnamespace名から推定しない。
- 実機の種類別件数: selection 30、correction 10、dialogue_correction 4、individual_value 9、value_feedback 13。
- 全namespaceのlist/fetchを2回実施し、全dense値・sparse値・全metadataが一致したバックアップを `local_backups/pinecone_vectors_20261124_v2/` に保存済み。全66件にuser_id/memory_type/textがあり、同じuser_idと記憶IDのnamespace間重複は0件。
- 最初の取得先pinecone_vectors_20261124は失敗時の空ディレクトリ。v2が照合済みバックアップ。SDKのresponse_infoにある可変リクエストIDはデータ一致判定から除外し、件数・ID・元ベクトル・metadataは全て比較する。
- SupabaseのREAD ONLY接続確認は成功していない。既存rag構造は既存DDL（documents/outbox/sync_receipts/embedding_profiles）を根拠として実装し、本番での追加DDL適用前にはpreflightで必ず照合する。

## 実装

| ファイル | 役割 |
|---|---|
| pinecone_client.py | 既存API互換のbackend切替、freeze、更新・論理削除・取得。既定はpinecone |
| pgvector_memory.py | PostgreSQLだけで保存・検索・更新・取得・論理削除。版を追記し旧ベクトルを残す |
| vector_embeddings.py | 固定commitのローカルE5、query/passage prefix、正規化、1024次元検証、float32バイト照合 |
| vector_filters.py | 現行で使用する$and/$or/$eq/$in、および$existsをパラメーター化SQLへ変換。未知演算子は拒否 |
| migration_tools/002_pgvector.sql | 既存表を変更しない追加DDL、pgvector型、所有者付きFK、RLS、現在版・確認状態の検索ビュー |
| migration_tools/vector_migration.py | READ ONLY調査・全件backup・検索投影準備・接続先確認・承認付き投入・全件照合・有効化 |
| migration_tools/requirements-vector.txt | ローカルEmbedding用の追加依存 |
| tests/test_pgvector_migration.py | バックアップ・欠損・改変・分離・切替ガード等の12件 |
| migration_tools/integration/vector_tests.py | 実PostgreSQL＋pgvector＋psycopgの保存・検索・移行・RLS等の9件 |

UI、研究上の入力・確認フロー、既存Google Sheets→PostgreSQL移行済み原本、GitHub Actionsは変更しない。既存のpinecone_record_id/pinecone_sync_status列は互換名として保持し、同期先だけを選択backendへ切り替える。

## 原ベクトルと検索用ベクトル

**原本層**: rag.pinecone_imports / pinecone_archiveへ、source namespace・ID・元user_id・memory_type・全metadata・sparse値・元次元・元dense値を保存する。pgvector値に加え元float32のbyteaも保存し、signed zeroも可逆に保全する。原本は上書き・削除しない。

**検索層**: rag.pgvector_memories / pgvector_versions / pgvector_heads。全source IDとmetadataを保ち、固定したローカルEmbeddingで別の検索投影を作る。source_batch/namespace/record_id/hashで原本と対応する。

Pineconeのホスト版とHugging Face版は同名モデルでも同一ベクトルになると断定できない。元ベクトルへ異なる実装のqueryベクトルを混ぜないため、検索投影は全文を再Embeddingする。原文・ID・分類・本人評価を生成し直す処理ではない。原ベクトルの一致は原本層で全成分のfloat32バイトを照合する。検索用ベクトルは別世代の1024次元として照合する。

モデルはintfloat/multilingual-e5-large、40桁commit hashを必須とする。queryはquery:、文書はpassage:、正規化あり。設定全体をrag.embedding_profilesへ登録し、アプリと有効profileが完全一致しない場合は拒否する。Embeddingはローカル実行でPineconeに依存しない。初回モデル取得後はLOCAL_ONLY=1で使用できる。

実モデルの重み取得・モデル品質評価は今回未実施。テストは決定的な1024次元fixtureを使い、実pgvectorの距離演算・条件・保存・履歴・分離を検証した。新しいEmbedding空間の検索順位がホスト版と完全一致するとは保証しない。本番有効化前に日本語の代表クエリで比較する。

## 検索・更新・削除の安全性

- 全検索に専用user_id列の固定条件を必須とする。metadata_filterのOR等で取り除けない。user_idとmemory_typeとtextはmetadataとも一致するDB制約を持つ。
- selectionは本人の選択記憶。correction/dialogue_correction/style_correctionはapp.current_correctionsの本人・現在版・種類に一致するものだけを検索する。
- individual_valueはapp.current_individual_valuesとの一致を必須とし、未確認・否定・判断不能・旧訂正版は検索に入らない。legacy value_feedbackやunknownは原本を保持するが、文面だけで確認済み価値観として再採用しない。
- 旧ownerがparticipantsに存在しなくても元IDのまま保存する。架空参加者は作らず、未登録ownerの記憶は検索ビューで除外する。
- 元user_id/text等が欠損するレコード、同一user_id・IDのnamespace間重複は原本を保持して有効化を止める。自動分類・自動マージしない。
- 保存の同一内容再試行は同じ版を返す。異内容更新は追記版＋現在版headの更新であり、Embedding前後の版をCAS照合する。競合は拒否する。
- delete_memoryは本人と記憶IDを指定するtombstone追記。Pinecone・archive・過去のpgvector版を物理削除しない。
- 初期実装はexact cosine検索。所有者・メタデータ・現在版条件を適用してからtop_kを決め、ANNのフィルター後件数不足を避ける。
- 新規rag表はRLS有効・一般クライアントへ権限なし。既存Streamlitと同様、サーバーのDB接続だけが操作する。

## 本番へ書き込まない準備コマンド

すべてのバックアップ・投影・照合出力はGit除外済みlocal_backups内へ新規作成する。既存出力の上書きはしない。

```powershell
# 本番はREAD ONLY。namespace名や個人データは端末へ出さずローカルreportへ保存。
venv\Scripts\python.exe -X utf8 -m migration_tools.vector_migration inspect `
  --output local_backups/vector_inspection_new.json

# 全namespace、元ベクトル、全metadataを2回取得する。
venv\Scripts\python.exe -X utf8 -m migration_tools.vector_migration export `
  --output local_backups/pinecone_final_new

# Embedding依存と公開モデルの固定リビジョンを準備する。
venv\Scripts\python.exe -m pip install -r migration_tools/requirements-vector.txt
$env:RAG_EMBEDDING_REVISION="<HF公式モデルの40桁commit hash>"
$env:RAG_EMBEDDING_LOCAL_ONLY="0"
# 公開モデルの重みだけを取得する。個人データは送信しない。
venv\Scripts\python.exe -c "import os; from vector_embeddings import _model; _model(os.environ['RAG_EMBEDDING_REVISION']); print('model cached')"
$env:RAG_EMBEDDING_LOCAL_ONLY="1"

# 個人データはローカルモデルだけで処理。Supabaseへはまだ書き込まない。
venv\Scripts\python.exe -X utf8 -m migration_tools.vector_migration prepare `
  --source local_backups/pinecone_final_new --output local_backups/vector_prepared_new

# Supabase接続はREAD ONLY。ragの既存列・拡張・owner・接続先を確認する。
venv\Scripts\python.exe -X utf8 -m migration_tools.vector_migration preflight `
  --directory local_backups/vector_prepared_new --output local_backups/vector_preflight_new.json
```

モデルは移行端末だけでなく**実際のStreamlit実行環境**にも同じcommit・依存・cacheを用意する。RAG設定は環境変数またはローカル.envに設定する。重複した設定を残さず、変更時は全writerを再起動する。migration_tools/.envのDB設定を置き換えない。

共有namespaceを使う場合だけPINECONE_NAMESPACEを明示する。今回の実機確認ではuser-memoriesは存在しないため、名前だけを根拠に設定しない。未指定なら既存のuser_id別namespaceを維持する。

## 明示承認後だけの本番操作（今回は未実行）

1. Streamlitを含む全RAG writerを停止し、処理中の書込も完了させる。環境変数RAG_WRITES_FROZEN=1を設定する。外部スクリプト等も停止する必要があり、環境変数だけで他クライアントの停止を保証しない。
2. 最終backupを取得・投影準備し、READ ONLY preflightを作る。取得済み66件のbackupを使う場合も、現在のsourceと一致しなければ切替は拒否する。
3. 接続先・DB識別子・poolerのルーティングfingerprint・追加DDL・snapshot・モデル設定を確認し、書込を承認する。
4. 以下の追加DDLと投入を実施する。既存表は変更せず、衝突時は停止する。vector拡張がextensions以外にある場合も自動移動せず停止する。

```powershell
# TARGETは秘密値を含まないpreflightのtarget欄。各コマンドは承認後のみ。
venv\Scripts\python.exe -X utf8 -m migration_tools.vector_migration apply-ddl `
  --directory local_backups/vector_prepared_new --plan local_backups/vector_preflight_new.json `
  --confirm-target "TARGET_HOST:5432/postgres" --approve-write
venv\Scripts\python.exe -X utf8 -m migration_tools.vector_migration import `
  --directory local_backups/vector_prepared_new --plan local_backups/vector_preflight_new.json `
  --confirm-target "TARGET_HOST:5432/postgres" --approve-write

# 独立したREAD ONLY照合。archive原本と検索投影の全成分・metadata・IDを確認する。
venv\Scripts\python.exe -X utf8 -m migration_tools.vector_migration verify `
  --directory local_backups/vector_prepared_new --output local_backups/vector_verified_new.json

# sourceを再読取し、元backupと一致し完全照合済みの場合だけ有効化する。
$env:RAG_WRITES_FROZEN="1"
venv\Scripts\python.exe -X utf8 -m migration_tools.vector_migration activate `
  --directory local_backups/vector_prepared_new --plan local_backups/vector_preflight_new.json `
  --confirm-target "TARGET_HOST:5432/postgres" --approve-write --confirm-writers-paused
```

5. 有効化後、全アプリでRAG_BACKEND=pgvectorと一致するRAG_EMBEDDING_REVISIONを設定し、RAG_WRITES_FROZEN=0で再開する。pgvectorの障害時にPineconeへ黙って戻る処理はない。同期保留分は既存の同期フローで再送する。

importは1トランザクションで原本と投影を保存し、COMMIT前に全件照合する。同じbatchの再実行は保存内容を照合して終了し、異なる元データで上書きしない。verifyは原本と初期投影を確認するため、その後の正当な更新・論理削除でも過去版の照合を続けられる。

## 検証・ロールバック

```powershell
venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
node --max-old-space-size=4096 migration_tools/integration/runtime_server.mjs `
  local_backups/prepared_20261124_postgres_v1 vector
```

移行前・検索層未使用ならRAG_BACKEND=pineconeのまま継続できる。切替後にpgvectorへ新規保存した記憶はPineconeへ二重書込しないため、新規書込後に単純なPinecone切戻しをすると検索から新規記憶が欠ける。受付を止めてPostgreSQLの版・原文を保全し、pgvector復旧または別途承認した再構築を選ぶ。Pinecone、archive、過去版を削除して切戻しを行わない。

参照: [pgvector](https://github.com/pgvector/pgvector)、[E5公式モデル](https://huggingface.co/intfloat/multilingual-e5-large)、[Pinecone legacy SDKのlist/fetch](https://sdk.pinecone.io/python/)。

# Gemini Embeddingへの追加移行

新規Embeddingの準備はGeminiを使用します。E5を用いる旧手順より先に [GEMINI_EMBEDDING.md](GEMINI_EMBEDDING.md) を確認してください。既存の有効モデルは承認切替まで維持されます。

