
import os
from dotenv import load_dotenv
from pinecone import Pinecone

# .envから環境変数を読み込む
load_dotenv()


# 明示切替前は既存Pineconeを維持し、未知backendを拒否する関数
def rag_backend():
    from vector_embeddings import setting
    value = setting("RAG_BACKEND", "pinecone")
    if value not in ("pinecone", "pgvector"):
        raise ValueError("RAG_BACKENDが不正です。")
    return value


# 最終バックアップ中は両保存先への書込を停止する関数
def check_rag_writes():
    from evaluation_context import assert_learning_allowed
    assert_learning_allowed()
    from vector_embeddings import setting
    if setting("RAG_WRITES_FROZEN", "0") == "1":
        raise RuntimeError("検索記憶の移行中です。原本保存後に検索同期を再試行してください。")


# 既存の個人別namespaceと明示指定された共有namespaceを扱う関数
def memory_namespace(user_id):
    from vector_embeddings import setting
    return setting("PINECONE_NAMESPACE") or user_id


# Pineconeに接続する関数
def get_pinecone_index():
    api_key = os.getenv("PINECONE_API_KEY")

    if not api_key:
        raise ValueError("PINECONE_API_KEYが設定されていません")

    client = Pinecone(api_key=api_key)
    index = client.Index("news-revision-memory")

    return index


# Pineconeへの接続を確認する関数
def test_connection():
    index = get_pinecone_index()

    stats = index.describe_index_stats()

    print("Pineconeへの接続に成功しました")
    print("登録レコード数:", stats.total_vector_count)



# ユーザーの記憶とメタデータをPineconeに登録する関数
def save_memory(memory_id, user_id, memory_type, text, metadata=None):
    from access_control import require_owner
    require_owner(user_id, write=True)
    check_rag_writes()
    if rag_backend() == "pgvector":
        from pgvector_memory import PgVectorMemoryStore
        return PgVectorMemoryStore().save(memory_id, user_id, memory_type, text, metadata)
    index = get_pinecone_index()

    # 検索用テキストと基本情報を設定する
    record = {
        "_id": memory_id,
        "text": text,
        "user_id": user_id,
        "memory_type": memory_type,
    }

    # 追加のメタデータがあれば登録する
    if metadata is not None:
        for key, value in metadata.items():
            if key in record:
                raise ValueError(f"予約済みの項目は上書きできません: {key}")
            record[key] = value

    index.upsert_records(
    namespace=memory_namespace(user_id),
    records=[record],
)



# 指定ユーザーの記憶をPineconeから検索する関数
def search_memories(user_id, query_text, memory_type=None, top_k=5, metadata_filter=None, fields=None):
    from access_control import require_owner
    require_owner(user_id)
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("検索対象の本人IDが必要です。")
    if rag_backend() == "pgvector":
        from pgvector_memory import PgVectorMemoryStore
        return PgVectorMemoryStore().search(user_id, query_text, memory_type, top_k, metadata_filter, fields)
    index = get_pinecone_index()

    # 記憶の種類を指定された場合は絞り込む
    search_filter = {}

    if memory_type is not None:
        search_filter["memory_type"] = {"$eq": memory_type}

    if metadata_filter:
        search_filter = {"$and": [search_filter, metadata_filter]} if search_filter else metadata_filter
    # 共有namespaceでも、呼出側フィルターでは所有者条件を取り除けない。
    search_filter = {"$and": [{"user_id": {"$eq": user_id}}, search_filter]} if search_filter else {"user_id": {"$eq": user_id}}

    # 検索条件を作成する
    query = {
        "inputs": {"text": query_text},
        "top_k": top_k,
    }

    if search_filter:
        query["filter"] = search_filter

    # ユーザー専用Namespaceから検索する
    results = index.search(
        namespace=memory_namespace(user_id),
        query=query,
        fields=fields,
    )

    return results


# pgvectorの版管理付き更新を同じ記憶IDに対して実行する関数
def update_memory(memory_id, user_id, memory_type, text, metadata=None, expected_version=None):
    from access_control import require_owner
    require_owner(user_id, write=True)
    check_rag_writes()
    if rag_backend() != "pgvector":
        raise ValueError("Pinecone原本の更新はこの操作では許可されていません。")
    from pgvector_memory import PgVectorMemoryStore
    return PgVectorMemoryStore().save(memory_id, user_id, memory_type, text, metadata, expected_version)


# Pineconeを削除せずpgvectorだけで記憶を論理削除する関数
def delete_memory(user_id, memory_id, expected_version=None):
    from access_control import require_owner
    require_owner(user_id, write=True)
    check_rag_writes()
    if rag_backend() != "pgvector":
        raise ValueError("Pinecone原本の削除は禁止されています。")
    from pgvector_memory import PgVectorMemoryStore
    return PgVectorMemoryStore().delete(user_id, memory_id, expected_version)


# pgvectorの本人の現在記憶を取得する関数
def fetch_memory(user_id, memory_id):
    from access_control import require_owner
    require_owner(user_id)
    if rag_backend() != "pgvector":
        raise ValueError("この取得APIはpgvector用です。Pinecone原本は読取バックアップで確認してください。")
    from pgvector_memory import PgVectorMemoryStore
    return PgVectorMemoryStore().fetch(user_id, memory_id)


if __name__ == "__main__":
    test_connection()




# SDK応答を通常の辞書へ変換する関数
def response_dict(response):
    if isinstance(response, dict):
        return response
    if hasattr(response, "to_dict"):
        return response.to_dict()
    if hasattr(response, "model_dump"):
        return response.model_dump()
    return dict(response)


# 本番を変更せずインデックスの方式とフィルタ設定を調査する関数
def inspect_index_configuration():
    client = Pinecone(api_key=os.getenv("PINECONE_API_KEY"))
    description = response_dict(client.describe_index("news-revision-memory"))
    return {key: description.get(key) for key in ("name", "dimension", "metric", "vector_type", "spec", "embed", "schema")}


# 指定Namespaceの全レコードをページ単位で読み取り専用取得する関数
def iter_memory_records(user_id, index=None):
    if not user_id:
        raise ValueError("ユーザーIDが必要です。")
    index = index or get_pinecone_index()
    for page in index.list(namespace=user_id):
        if isinstance(page, (list, tuple)):
            ids = [item if isinstance(item, str) else item.id for item in page]
        else:
            data = response_dict(page)
            ids = [item["id"] if isinstance(item, dict) else item.id for item in data.get("vectors", [])]
        if not ids:
            continue
        fetched = response_dict(index.fetch(ids=ids, namespace=user_id))
        for record_id, vector in fetched.get("vectors", {}).items():
            vector = response_dict(vector)
            yield {"id": record_id, "fields": vector.get("metadata", {}), "namespace": user_id}


# 調査結果が既存Records APIのテキスト埋め込み方式か検証する関数
def validate_integrated_index_configuration(description):
    description = response_dict(description)
    if description.get("name") not in (None, "news-revision-memory"):
        raise ValueError("想定したnews-revision-memory以外のインデックスです。")
    schema = description.get("schema")
    schema_model = None
    if schema is not None:
        if not isinstance(schema, dict) or not isinstance(schema.get("fields"), dict):
            raise ValueError("インデックスのschema.fieldsを確認できません。")
        fields = schema["fields"]
        text = fields.get("text")
        if not isinstance(text, dict) or text.get("type") != "semantic_text":
            raise ValueError("text列がRecords API用のsemantic_textではありません。Documents API等の方式を確認してください。")
        schema_model = text.get("model")
        if not isinstance(schema_model, str) or not schema_model.strip():
            raise ValueError("semantic_textの埋め込みモデルを確認できません。")
        for name, field in fields.items():
            if not isinstance(field, dict):
                raise ValueError(f"schema.fieldsの定義が不正です: {name}")
            if any(field.get(feature) is not None for feature in ("embed", "sparse_embed", "full_text_search")):
                raise ValueError(f"Documents API用の検索フィールドが含まれています: {name}")
            if name != "text" and field.get("type") not in (None, "string", "integer", "float", "boolean", "string_list"):
                raise ValueError(f"既存Records APIと整合しない追加フィールドです: {name}")
    embed = description.get("embed")
    if embed is not None:
        if not isinstance(embed, dict) or embed.get("field_map") != {"text": "text"}:
            raise ValueError("embed.field_mapが既存保存先のtext列と一致しません。")
        model = embed.get("model")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("embedの埋め込みモデルを確認できません。")
        if schema_model is not None and model != schema_model:
            raise ValueError("embed.modelとschema.fields.text.modelが一致しません。")
    elif schema_model is None:
        raise ValueError("text列への統合埋め込み設定を確認できません。")
    # SDK 10のembedはsemantic_textから再構成される互換ビュー。
    # schemaだけが返る場合も、唯一のsemantic_textがtextなら同じ設定と確認できる。
    return True


# 既存レコードだけでlist・fetch・searchの実機互換性を読み取り専用検証する関数
def verify_records_api_compatibility(user_id, description=None, index=None):
    import inspect
    from importlib.metadata import version

    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("検証対象の既存Namespaceを指定してください。")
    if description is None:
        description = inspect_index_configuration()
    validate_integrated_index_configuration(description)
    index = index if index is not None else get_pinecone_index()
    for name in ("upsert_records", "search", "list", "fetch"):
        if not callable(getattr(index, name, None)):
            raise ValueError(f"インストール済みSDKに必要なAPIがありません: {name}")
    first_page = next(iter(index.list(namespace=user_id, limit=1, timeout=15)), None)
    if first_page is None:
        raise ValueError("既存レコードがないため読み取り互換性を確認できません。書き込みは行いません。")
    if isinstance(first_page, (list, tuple)):
        ids = [item if isinstance(item, str) else item.id for item in first_page]
    else:
        ids = [item["id"] if isinstance(item, dict) else item.id
               for item in response_dict(first_page).get("vectors", [])]
    if not ids or not isinstance(ids[0], str) or not ids[0]:
        raise ValueError("listの応答から既存レコードIDを取得できません。")
    sample_id = ids[0]
    fetched = response_dict(index.fetch(ids=[sample_id], namespace=user_id, timeout=15))
    if fetched.get("namespace", user_id) != user_id:
        raise ValueError("fetchの応答Namespaceが検証対象と一致しません。")
    vectors = fetched.get("vectors")
    if not isinstance(vectors, dict) or sample_id not in vectors:
        raise ValueError("listで取得したレコードをfetchできません。再試行前に整合性を確認してください。")
    metadata = response_dict(vectors[sample_id]).get("metadata")
    if not isinstance(metadata, dict) or not isinstance(metadata.get("text"), str) or not metadata["text"].strip():
        raise ValueError("fetchで既存レコードのtext列を確認できません。")
    if metadata.get("user_id") != user_id:
        raise ValueError("既存レコードのuser_idがNamespaceと一致しません。")
    # upsert_recordsは呼ばず、実在するIDと本文に対するSDK引数の整合だけを確認する。
    inspect.signature(index.upsert_records).bind(namespace=user_id,
        records=[{"_id": sample_id, "text": metadata["text"]}])
    response = response_dict(index.search(namespace=user_id,
        query={"inputs": {"text": metadata["text"].strip()[:128]}, "top_k": 1,
               "filter": {"user_id": {"$eq": user_id}}},
        fields=["text", "user_id", "memory_type"], timeout=15))
    result = response.get("result")
    hits = result.get("hits") if isinstance(result, dict) else None
    if not isinstance(hits, list) or not hits:
        raise ValueError("searchで既存レコードを取得できないため互換性は未確認です。")
    for hit in hits:
        fields = hit.get("fields", {}) if isinstance(hit, dict) else {}
        if fields.get("user_id") != user_id or not isinstance(fields.get("text"), str) or not fields["text"].strip():
            raise ValueError("searchの応答で本人のtext列を確認できません。")
    return {"index": "news-revision-memory", "namespace": user_id,
            "sdk_version": version("pinecone"), "configuration": "compatible_legacy_integrated",
            "list": "verified", "fetch": "verified", "search": "verified",
            "upsert_records": "schema_and_sdk_signature_verified_write_not_executed",
            "writes_performed": False}
