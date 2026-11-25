"""schema判定とRecords APIの読み取り専用プローブの回帰テスト。"""
import copy
import inspect
import socket
import unittest
from unittest.mock import Mock, patch

from pinecone_client import (validate_integrated_index_configuration,
                             verify_records_api_compatibility, inspect_index_configuration)


# 報告された実インデックスの設定をモックとして作る関数
def compatible_description():
    return {"name": "news-revision-memory",
            "embed": {"model": "multilingual-e5-large", "field_map": {"text": "text"}},
            "schema": {"fields": {"text": {"type": "semantic_text", "model": "multilingual-e5-large"}}},
            "spec": {"serverless": {"read_capacity": {"mode": "OnDemand"}}}}


class RecordsCompatibilityTests(unittest.TestCase):
    # テスト中の通信を禁止して既存レコードの応答を準備する関数
    def setUp(self):
        block = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        block.start()
        self.addCleanup(block.stop)
        self.index = Mock(spec=["list", "fetch", "search", "upsert_records"])
        self.index.list.return_value = iter([{"vectors": [{"id": "existing-1"}]}])
        self.index.fetch.return_value = {"namespace": "P0001", "vectors": {"existing-1": {
            "metadata": {"user_id": "P0001", "text": "既存の本人原文", "memory_type": "correction"}}}}
        self.index.search.return_value = {"result": {"hits": [{"id": "existing-1",
            "fields": {"user_id": "P0001", "text": "既存の本人原文", "memory_type": "correction"}}]}}

    # 実設定のsemantic_textとOnDemandが受け入れられることを検証する関数
    def test_actual_semantic_text_configuration_is_supported(self):
        self.assertTrue(validate_integrated_index_configuration(compatible_description()))

    # SDK10の本物の応答モデルとAPI引数を通信せず検証する関数
    def test_installed_sdk_model_and_method_signatures(self):
        from pinecone import Index, IndexModel
        import msgspec
        description = msgspec.convert({"name": "news-revision-memory", "status": {"ready": True, "state": "Ready"},
            "schema": compatible_description()["schema"], "deployment": {"deployment_type": "managed", "cloud": "aws", "region": "us-east-1"},
            "deletion_protection": "disabled"}, type=IndexModel)
        self.assertEqual(description.embed.field_map, {"text": "text"})
        self.assertEqual(description.embed.model, "multilingual-e5-large")
        self.assertTrue(validate_integrated_index_configuration(description))
        kwargs = {
            "upsert_records": {"namespace": "P0001", "records": [{"_id": "existing-1", "text": "既存原文"}]},
            "search": {"namespace": "P0001", "query": {"inputs": {"text": "既存原文"}, "top_k": 1}, "fields": ["text"], "timeout": 15},
            "list": {"namespace": "P0001", "limit": 1, "timeout": 15},
            "fetch": {"namespace": "P0001", "ids": ["existing-1"], "timeout": 15}}
        for name, values in kwargs.items():
            inspect.signature(getattr(Index, name)).bind(None, **values)

    # 互換embedが省略されたSDK10の正規schemaも判定できることを検証する関数
    def test_schema_only_semantic_text_is_supported(self):
        description = compatible_description()
        del description["embed"]
        self.assertTrue(validate_integrated_index_configuration(description))

    # schemaがない旧形式でもモデルと正しいマッピングを必須にする関数
    def test_legacy_embed_requires_model_and_exact_mapping(self):
        self.assertTrue(validate_integrated_index_configuration({"embed": compatible_description()["embed"]}))
        for embed in ({"field_map": {"text": "text"}}, {"model": "multilingual-e5-large", "field_map": {"other": "text"}},
                      {"model": "multilingual-e5-large", "field_map": {"text": "body"}}, {"model": "", "field_map": {"text": "text"}}):
            with self.subTest(embed=embed), self.assertRaises(ValueError):
                validate_integrated_index_configuration({"embed": embed})

    # 埋め込み設定のモデル不一致と誤ったtextマッピングを拒否する関数
    def test_mismatched_embed_is_rejected(self):
        for key, value in (("model", "different-model"), ("field_map", {"text": "body"})):
            description = compatible_description()
            description["embed"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_integrated_index_configuration(description)

    # Documents API専用のstring埋め込み・全文検索・ベクトル形式を拒否する関数
    def test_document_and_vector_fields_are_rejected(self):
        for field in ({"type": "string", "embed": {"model": "multilingual-e5-large"}},
                      {"type": "string", "full_text_search": {}}, {"type": "dense_vector", "dimension": 1024}):
            description = compatible_description()
            description["schema"]["fields"]["text"] = field
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_integrated_index_configuration(description)

    # 複数の埋め込み列と不明な追加検索列を拒否する関数
    def test_ambiguous_additional_fields_are_rejected(self):
        for field in ({"type": "semantic_text", "model": "multilingual-e5-large"},
                      {"type": "sparse_vector"}, {"type": "unknown"},
                      {"type": "string", "embed": {"model": "model"}}, {"type": "string", "full_text_search": {}}):
            description = compatible_description()
            description["schema"]["fields"]["other"] = field
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_integrated_index_configuration(description)

    # 通常のメタデータ列はschemaがあっても拒否しないことを検証する関数
    def test_metadata_fields_are_supported(self):
        description = compatible_description()
        description["schema"]["fields"].update({"user_id": {"filterable": True}, "source_type": {"type": "string"}, "evidence_count": {"type": "integer"}})
        self.assertTrue(validate_integrated_index_configuration(description))

    # 不明・不正なschemaとモデルなし・別インデックスを拒否する関数
    def test_missing_or_invalid_configuration_is_rejected(self):
        descriptions = [{}, {"embed": None}, {"schema": {}}, {"schema": {"fields": []}},
            {"schema": {"fields": {}}}, {"schema": {"fields": {"text": {"type": "semantic_text"}}}}]
        wrong_name = compatible_description()
        wrong_name["name"] = "other-index"
        descriptions.append(wrong_name)
        for description in descriptions:
            with self.subTest(description=description), self.assertRaises(ValueError):
                validate_integrated_index_configuration(description)

    # describeからのschemaとembedがそのまま検証へ渡ることを確認する関数
    def test_inspect_preserves_schema_and_model(self):
        client = Mock()
        client.describe_index.return_value = compatible_description()
        with patch("pinecone_client.Pinecone", return_value=client):
            description = inspect_index_configuration()
        self.assertTrue(validate_integrated_index_configuration(description))
        client.describe_index.assert_called_once_with("news-revision-memory")

    # 既存レコードだけを指定Namespaceで読み書きなしに検証する関数
    def test_read_only_probe_never_writes(self):
        report = verify_records_api_compatibility("P0001", compatible_description(), self.index)
        self.assertEqual(report["sdk_version"], "10.0.0")
        self.assertEqual(report["search"], "verified")
        self.assertFalse(report["writes_performed"])
        self.index.upsert_records.assert_not_called()
        self.index.list.assert_called_once_with(namespace="P0001", limit=1, timeout=15)
        self.index.fetch.assert_called_once_with(ids=["existing-1"], namespace="P0001", timeout=15)
        self.assertEqual(self.index.search.call_args.kwargs["query"]["inputs"]["text"], "既存の本人原文")
        self.assertNotIn("既存の本人原文", str(report))

    # 空のNamespaceを成功として扱わず書き込まないことを検証する関数
    def test_empty_namespace_is_inconclusive(self):
        self.index.list.return_value = iter([])
        with self.assertRaisesRegex(ValueError, "既存レコードがない"):
            verify_records_api_compatibility("P0001", compatible_description(), self.index)
        self.index.fetch.assert_not_called()
        self.index.upsert_records.assert_not_called()

    # 設定不一致時は読み取りAPIにも進まないことを検証する関数
    def test_invalid_configuration_stops_before_probe(self):
        description = compatible_description()
        description["embed"]["model"] = "different-model"
        with self.assertRaises(ValueError):
            verify_records_api_compatibility("P0001", description, self.index)
        self.index.list.assert_not_called()
        self.index.upsert_records.assert_not_called()

    # list・fetch・searchのAPI例外を握りつぶさないことを検証する関数
    def test_read_api_errors_propagate(self):
        for name in ("list", "fetch", "search"):
            with self.subTest(name=name):
                self.index.list.return_value = iter([{"vectors": [{"id": "existing-1"}]}])
                getattr(self.index, name).side_effect = RuntimeError("API failed")
                with self.assertRaisesRegex(RuntimeError, "API failed"):
                    verify_records_api_compatibility("P0001", compatible_description(), self.index)
                getattr(self.index, name).side_effect = None
        self.index.upsert_records.assert_not_called()

    # 本人のレコードが読めない応答を未検証のまま停止する関数
    def test_invalid_read_responses_are_rejected(self):
        for bad_response in ({"vectors": {}}, {"namespace": "P0002", "vectors": {}},
                             {"vectors": {"existing-1": {"metadata": {"text": "原文", "user_id": "P0002"}}}},
                             {"vectors": {"existing-1": {"metadata": {"user_id": "P0001"}}}}):
            self.index.list.return_value = iter([{"vectors": [{"id": "existing-1"}]}])
            self.index.fetch.return_value = bad_response
            with self.subTest(response=bad_response), self.assertRaises(ValueError):
                verify_records_api_compatibility("P0001", compatible_description(), self.index)
        self.index.upsert_records.assert_not_called()

    # searchが空または他人の応答なら互換確認済みにしないことを検証する関数
    def test_empty_or_wrong_owner_search_is_rejected(self):
        for result in ({"result": {"hits": []}}, {"unexpected": []},
                       {"result": {"hits": [{"fields": {"user_id": "P0002", "text": "原文"}}]}}):
            self.index.list.return_value = iter([{"vectors": [{"id": "existing-1"}]}])
            self.index.search.return_value = result
            with self.subTest(response=result), self.assertRaises(ValueError):
                verify_records_api_compatibility("P0001", compatible_description(), self.index)
        self.index.upsert_records.assert_not_called()


if __name__ == "__main__":
    unittest.main()
