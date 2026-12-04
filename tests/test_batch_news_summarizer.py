"""Summary contract and sanitized diagnostics without external calls."""
import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch
import batch_news_summarizer as summary


class BatchSummaryTests(unittest.TestCase):
    def news(self):
        return [{"title": f"記事{i}", "article_text": "元の本文", "summary": "RSS概要"} for i in range(1, 6)]

    def response(self):
        return {"articles": [{"number": i, "summary": f"要約{i}。", "main_issue": ""} for i in range(5, 0, -1)]}

    def test_schema_and_existing_mapping(self):
        news = self.news()
        with patch.object(summary, "LLM_PROVIDER", "gemini"), patch.object(summary, "call_llm", return_value=json.dumps(self.response())) as call:
            self.assertIs(summary.summarize_news_batch(news), news)
        self.assertEqual([n["ai_summary"] for n in news], [f"要約{i}。" for i in range(1, 6)])
        call.assert_called_once()
        kwargs = call.call_args.kwargs
        self.assertEqual(kwargs["thinking_level"], "minimal")
        self.assertNotIn("max_completion_tokens", kwargs)
        schema = kwargs["json_schema"]["properties"]["articles"]
        self.assertEqual((schema["minItems"], schema["maxItems"]), (5, 5))
        self.assertEqual(schema["items"]["properties"]["number"]["type"], "integer")

    def test_non_gemini_keeps_json_mode(self):
        for provider in ("groq", "ollama"):
            with patch.object(summary, "LLM_PROVIDER", provider), patch.object(summary, "call_llm", return_value=json.dumps(self.response())) as call:
                summary.summarize_news_batch(self.news())
            self.assertNotIn("json_schema", call.call_args.kwargs)
            self.assertTrue(call.call_args.kwargs["json_mode"])

    def test_bad_responses_do_not_partially_update_and_log_only_codes(self):
        valid = self.response()
        missing = copy.deepcopy(valid)
        missing["articles"].pop()
        duplicate = copy.deepcopy(valid)
        duplicate["articles"][1]["number"] = 5
        empty = copy.deepcopy(valid)
        empty["articles"][0]["summary"] = " "
        string_id = copy.deepcopy(valid)
        string_id["articles"][0]["number"] = "5"
        for payload, code in (("private-output {", "json_parse"), ([], "root_object"), ({}, "articles_list"), ({"articles": [None]}, "article_object"), (missing, "article_count"), (duplicate, "number_duplicate"), (empty, "summary_empty_or_type"), (string_id, "number_type")):
            news = self.news()
            before = copy.deepcopy(news)
            output = io.StringIO()
            text = payload if isinstance(payload, str) else json.dumps(payload)
            with patch.object(summary, "call_llm", return_value=text), redirect_stdout(output):
                with self.assertRaises(ValueError):
                    summary.summarize_news_batch(news)
            self.assertEqual(news, before)
            self.assertIn(code, output.getvalue())
            self.assertNotIn("private-output", output.getvalue())
            self.assertNotIn("元の本文", output.getvalue())

    def test_api_error_is_not_logged(self):
        output = io.StringIO()
        with patch.object(summary, "call_llm", side_effect=RuntimeError("private-key")), redirect_stdout(output):
            with self.assertRaises(RuntimeError):
                summary.summarize_news_batch(self.news())
        self.assertIn("llm_response", output.getvalue())
        self.assertNotIn("private-key", output.getvalue())

    def test_empty_batch_does_not_call_api(self):
        with patch.object(summary, "call_llm") as call:
            self.assertEqual(summary.summarize_news_batch([]), [])
        call.assert_not_called()

    def test_gemini_schema_thinking_and_truncation_diagnostics(self):
        from llm import gemini_client
        import llm
        sdk = Mock()
        for reason in ("STOP", "MAX_TOKENS", "SAFETY", "private-response"):
            sdk.reset_mock()
            sdk.models.generate_content.return_value = SimpleNamespace(text=json.dumps(self.response()), usage_metadata=None, candidates=[SimpleNamespace(finish_reason=reason)])
            output = io.StringIO()
            with patch.object(summary, "LLM_PROVIDER", "gemini"), patch.object(summary, "call_llm", llm.call_llm), patch.object(llm, "LLM_PROVIDER", "gemini"), patch.object(llm, "_provider_call", gemini_client.call_llm), patch.object(gemini_client, "GEMINI_MODEL", "gemini-3.6-flash"), patch.object(gemini_client.os, "getenv", return_value="test"), patch.object(gemini_client.genai, "Client", return_value=sdk), redirect_stdout(output):
                if reason == "STOP":
                    summary.summarize_news_batch(self.news())
                else:
                    with self.assertRaises(RuntimeError):
                        summary.summarize_news_batch(self.news())
            sdk.models.generate_content.assert_called_once()
            config = sdk.models.generate_content.call_args.kwargs["config"]
            self.assertEqual(config.response_mime_type, "application/json")
            self.assertIn("articles", config.response_json_schema["properties"])
            self.assertEqual(config.thinking_config.thinking_level.value.lower(), "minimal")
            self.assertIsNone(config.max_output_tokens)
            if reason != "STOP":
                diagnostic = reason if reason in ("MAX_TOKENS", "SAFETY") else "UNKNOWN"
                self.assertIn(diagnostic, output.getvalue())
            self.assertNotIn("private-response", output.getvalue())
