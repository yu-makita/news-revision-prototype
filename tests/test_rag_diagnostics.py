import json
import os
import unittest
from unittest.mock import Mock, patch

from rag_diagnostics import diagnostic_step
from vector_embeddings import GeminiEmbedder
from pgvector_memory import PgVectorMemoryStore
import runtime_settings


class RagDiagnosticsTests(unittest.TestCase):
    def test_cloud_top_level_secrets_reach_embedding_without_dotenv(self):
        from pathlib import Path
        secrets = {"GEMINI_API_KEY": "cloud-fixture-key", "RAG_BACKEND": "pgvector"}
        with patch.dict(os.environ, {}, clear=True), patch("streamlit.secrets", secrets), \
             patch.object(Path, "exists", return_value=False):
            runtime_settings.bootstrap_streamlit()
            self.assertEqual(runtime_settings.setting("GEMINI_API_KEY"), "cloud-fixture-key")
            with patch("google.genai.Client") as factory:
                GeminiEmbedder(cache={}).call_api("synthetic", "RETRIEVAL_QUERY")
                self.assertEqual(factory.call_args.kwargs["api_key"], "cloud-fixture-key")

    def test_missing_key_fails_before_client_and_logs_only_safe_metadata(self):
        with patch("vector_embeddings.setting", return_value=None), \
             patch("runtime_settings.setting", return_value=None), patch("google.genai.Client") as factory, \
             self.assertLogs("rag.diagnostics", level="ERROR") as logs:
            with self.assertRaises(RuntimeError):
                GeminiEmbedder(cache={}).call_api("private original", "RETRIEVAL_QUERY")
        factory.assert_not_called()
        self.assertIn('"stage": "embedding.api_key"', logs.output[0])
        self.assertNotIn("private original", str(logs.output))

    def test_exception_message_and_traceback_are_never_logged(self):
        error = RuntimeError("password secret-host private-user original-text")
        with patch("runtime_settings.setting", return_value="secret-key"), \
             self.assertLogs("rag.diagnostics", level="ERROR") as logs:
            with self.assertRaises(RuntimeError) as raised:
                with diagnostic_step("pgvector.search_initialization"):
                    raise error
        self.assertIs(raised.exception, error)
        record = json.loads(logs.records[0].getMessage())
        self.assertEqual(record["backend"], "invalid")
        self.assertTrue(record["embedding_key_present"])
        self.assertIsNone(logs.records[0].exc_info)
        for secret in ("password", "secret-host", "private-user", "original-text", "secret-key"):
            self.assertNotIn(secret, str(logs.output))

    def test_inactive_profile_fails_before_embedding(self):
        conn, embedder = Mock(), Mock()
        conn.execute.return_value.fetchone.return_value = None
        with self.assertLogs("rag.diagnostics", level="ERROR") as logs:
            with self.assertRaises(RuntimeError):
                PgVectorMemoryStore(database=Mock(), embedder=embedder).ready_profile(conn)
        embedder.encode.assert_not_called()
        self.assertIn("pgvector.profile_validation", str(logs.output))

    def test_db_failure_reports_sqlstate_without_db_detail(self):
        import psycopg
        conn = Mock()
        conn.execute.side_effect = psycopg.errors.UndefinedTable("private-sql secret-host")
        with self.assertLogs("rag.diagnostics", level="ERROR") as logs:
            with self.assertRaises(psycopg.errors.UndefinedTable):
                PgVectorMemoryStore(database=Mock()).ready_profile(conn)
        record = json.loads(logs.records[0].getMessage())
        self.assertEqual(record["stage"], "pgvector.profile_query")
        self.assertEqual(record["sqlstate"], "42P01")
        self.assertNotIn("private-sql", str(logs.output))
