import ast
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


class ThinkingTests(TestCase):
    def response(self, reason="STOP", text="ok"):
        return SimpleNamespace(text=text, usage_metadata=None,
                              candidates=[SimpleNamespace(finish_reason=reason)])

    def test_supported_levels_and_json_schema(self):
        from llm import gemini_client as client
        for level in ("minimal", "low", "medium"):
            sdk = Mock()
            sdk.models.generate_content.return_value = self.response(text='{"results":[]}')
            with patch.object(client, "GEMINI_MODEL", "gemini-3.6-flash"), patch.object(client.os, "getenv", return_value="test"), patch.object(client.genai, "Client", return_value=sdk):
                self.assertEqual(client.call_llm("prompt", json_schema={"type": "object"}, thinking_level=level), '{"results":[]}')
            sdk.models.generate_content.assert_called_once()
            config = sdk.models.generate_content.call_args.kwargs["config"]
            self.assertEqual(config.thinking_config.thinking_level.value.lower(), level)
            self.assertEqual(config.response_mime_type, "application/json")
            self.assertEqual(config.response_json_schema, {"type": "object"})

    def test_other_models_keep_original_config(self):
        from llm import gemini_client as client
        sdk = Mock()
        sdk.models.generate_content.return_value = self.response()
        with patch.object(client, "GEMINI_MODEL", "other-model"), patch.object(client.os, "getenv", return_value="test"), patch.object(client.genai, "Client", return_value=sdk):
            client.call_llm("prompt", thinking_level="low")
        self.assertIsNone(sdk.models.generate_content.call_args.kwargs["config"].thinking_config)

    def test_other_providers_do_not_receive_thinking(self):
        import llm
        for provider in ("groq", "ollama"):
            with patch.object(llm, "LLM_PROVIDER", provider), patch.object(llm, "_provider_call", return_value="ok") as call:
                self.assertEqual(llm.call_llm("p", temperature=.2, thinking_level="low"), "ok")
                call.assert_called_once_with("p", temperature=.2)

    def test_incomplete_or_empty_response_is_rejected_without_retry(self):
        from llm import gemini_client as client
        for response in (self.response("MAX_TOKENS"), self.response("SAFETY"), self.response(text="  "), SimpleNamespace(candidates=[], usage_metadata=None)):
            sdk = Mock()
            sdk.models.generate_content.return_value = response
            with patch.object(client.os, "getenv", return_value="test"), patch.object(client.genai, "Client", return_value=sdk):
                with self.assertRaises(RuntimeError):
                    client.call_llm("prompt")
            sdk.models.generate_content.assert_called_once()

    def test_process_specific_call_sites(self):
        expected = {
            "dialogue_generator.py": ["low", "medium"],
            "opinion_generator.py": ["minimal", "low", "low", "low"],
            "review_generator.py": ["minimal", "medium"],
            "speech_style.py": ["minimal"],
            "value_learning.py": ["medium"],
            "news_recommender.py": ["low", "minimal"],
            "batch_news_summarizer.py": ["minimal"],
        }
        root = Path(__file__).resolve().parents[1]
        for file, levels in expected.items():
            tree = ast.parse((root / file).read_text(encoding="utf-8"))
            calls = sorted((n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in {"call_llm", "llm_fn"}), key=lambda n: (n.lineno, n.col_offset))
            self.assertEqual([next(k.value.value for k in n.keywords if k.arg == "thinking_level") for n in calls], levels, file)

    def test_dialogue_one_sdk_request_preserves_context_and_metrics(self):
        import dialogue_generator as generator
        import llm
        from llm import gemini_client as client
        sdk = Mock()
        sdk.models.generate_content.return_value = self.response(text="安全なら検討するよ。")
        persona = {"profile": {"speech_style_id": "frank", "big5": {"extraversion": 50}},
                   "topic_memories": ["本人が提供した経験と知識"],
                   "individual_values": ["本人の判断基準"], "common_values": ["本人の価値観"],
                   "style_instructions": ["過去の話し方訂正"]}
        messages = [{"msg_id": "m1", "speaker_id": "P2", "content": "相手の直前の発言"}]
        corrections = [{"msg_id": "m1", "speaker_id": "P2", "final_type": "style", "correction_text": "相手専用の口調"},
                       {"msg_id": "m2", "speaker_id": "P1", "final_type": "style", "correction_text": "今回の本人の口調"}]
        with patch.object(generator, "call_llm", llm.call_llm), patch.object(llm, "LLM_PROVIDER", "gemini"), patch.object(llm, "_provider_call", client.call_llm), patch.object(client, "GEMINI_MODEL", "gemini-3.6-flash"), patch.object(client.os, "getenv", return_value="test"), patch.object(client.genai, "Client", return_value=sdk), patch("performance_metrics.emit") as emit:
            result = generator.generate_dialogue_turn("P1", persona, {"text": "導入の判断"}, messages, corrections)
        sdk.models.generate_content.assert_called_once()
        config = sdk.models.generate_content.call_args.kwargs['config']
        self.assertEqual(config.max_output_tokens,2048)
        self.assertEqual(config.thinking_config.thinking_level.value.lower(),'low')
        prompt = sdk.models.generate_content.call_args.kwargs["contents"]
        self.assertIn('発言本文は 300 トークン以内',prompt)
        self.assertIn('100〜150文字',prompt)
        for text in ("本人が提供した経験と知識", "本人の判断基準", "本人の価値観", "相手の直前の発言", "過去の話し方訂正", "今回の本人の口調", "50"):
            self.assertIn(text, prompt)
        self.assertNotIn("相手専用の口調", prompt)
        self.assertEqual(result["content"], "安全なら検討するよ。")
        self.assertEqual(set(result), {"content", "llm_elapsed", "total_elapsed"})
        event = next(c.args[0] for c in emit.call_args_list if c.args[0]["operation"] == "dialogue.generate_turn")
        self.assertEqual(event["api_counts"], {"gemini_llm": 1})

    # Gemini対話だけに推論予算を追加し他プロバイダと大きな指定上限を維持する関数
    def test_dialogue_thinking_reserve_is_scoped(self):
        import llm
        from llm import gemini_client
        from dialogue_generator import dialogue_api_token_budget
        for provider in ('groq','ollama','gemini'):
            for model in ('gemini-3.6-flash','models/gemini-3.6-flash','other-model'):
                with patch.object(llm,'LLM_PROVIDER',provider),patch.object(gemini_client,'GEMINI_MODEL',model):
                    expected=2048 if provider=='gemini' and model.removeprefix('models/')=='gemini-3.6-flash' else 300
                    self.assertEqual(dialogue_api_token_budget(300),expected)
                    self.assertEqual(dialogue_api_token_budget(4096),4096)
