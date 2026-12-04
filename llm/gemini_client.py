
import json
import os
import time
from performance_metrics import Span, timed

from dotenv import load_dotenv
from google import genai
from google.genai import types


load_dotenv()

GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-3.8-flash",
)


# Gemini APIを使ってLLMを呼び出す関数
@timed('llm.gemini')
# Gemini応答の生成と検証を計測する関数
def call_llm(
    prompt: str,
    json_mode: bool = False,
    temperature: float = 0.3,
    max_completion_tokens: int | None = None,
    json_schema: dict | None = None,
    *,
    thinking_level: str | None = None,
) -> str:

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY が設定されていません。"
        )

    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=60000))

    # APIに渡す設定を作成
    config_params = {
    "temperature": temperature,
    }

    if thinking_level is not None and GEMINI_MODEL.removeprefix("models/") == "gemini-3.6-flash":
        if thinking_level not in {"minimal", "low", "medium", "high"}:
            raise ValueError("未対応のThinking設定です。")
        config_params["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)

    if max_completion_tokens is not None:
        config_params["max_output_tokens"] = max_completion_tokens

    # JSON形式が必要な場合
    if json_mode or json_schema is not None:
        config_params["response_mime_type"] = "application/json"
    if json_schema is not None:
        config_params["response_json_schema"] = json_schema

    # API呼び出し時間を計測
    api_start = time.perf_counter()

    with Span('gemini.generate_request', api='gemini_llm'):
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(**config_params),
        )

    elapsed_time = time.perf_counter() - api_start

    print(f"【Gemini】モデル：{GEMINI_MODEL}")
    print(f"【Gemini】API呼び出し実時間：{elapsed_time:.2f}秒")

    # トークン使用量を表示
    usage = response.usage_metadata

    if usage:
        print(f"【Gemini】入力トークン：{usage.prompt_token_count}")
        print(f"【Gemini】出力トークン：{usage.candidates_token_count}")
        print(f"【Gemini】合計トークン：{usage.total_token_count}")

    candidates = response.candidates
    if not candidates:
        print(json.dumps({"event": "gemini_response_failure", "reason": "NO_CANDIDATES"}))
        raise RuntimeError("Geminiから有効な応答が返されませんでした。")
    reason = candidates[0].finish_reason
    reason = getattr(reason, "value", reason)
    if reason == "MAX_TOKENS":
        print(json.dumps({"event": "gemini_response_failure", "reason": "MAX_TOKENS"}))
        raise RuntimeError("Geminiの応答が出力上限で中断されました。再試行してください。")
    if reason != "STOP":
        safe_reason = reason if reason in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "OTHER", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "IMAGE_SAFETY"} else "UNKNOWN"
        print(json.dumps({"event": "gemini_response_failure", "reason": safe_reason}))
        raise RuntimeError("Geminiの応答が正常に完了しませんでした。")
    content = response.text

    if not isinstance(content, str) or not content.strip():
        print(json.dumps({"event": "gemini_response_failure", "reason": "EMPTY_TEXT"}))
        raise RuntimeError(
            "Geminiから空の応答が返されました。"
        )

    return content.strip()
