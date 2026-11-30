import os
from performance_metrics import Span, timed

from dotenv import load_dotenv
from groq import Groq


load_dotenv()

GROQ_MODEL = os.getenv(
    "GROQ_MODEL",
    "qwen/qwen3.8-27b",
)


# Groq APIを使ってLLMを呼び出す関数
@timed('llm.groq')
# Groq応答の生成と検証を計測する関数
def call_llm(
    prompt: str,
    json_mode: bool = False,
    temperature: float = 0.3,
    max_completion_tokens: int = 800,
    json_schema: dict | None = None,
) -> str:

    api_key = os.getenv(
        "GROQ_API_KEY"
    )

    if not api_key:
        raise RuntimeError(
            "GROQ_API_KEY が設定されていません。"
        )

    client = Groq(
        api_key=api_key, timeout=60., max_retries=0,
    )


    # SDKがJSON Schemaの指定を受け取れるか、通信前に確認する。
    if json_schema is not None:
        import inspect

        if "response_format" not in inspect.signature(client.chat.completions.create).parameters:
            raise RuntimeError("Groq SDKがStructured Outputsに対応していません。groqを更新してください。")

    # ==========================================
    # APIに渡す設定を作成
    # ==========================================
    request_params = {
        "model": GROQ_MODEL,
        "messages": [
            {
                "role": "user",
                "content": prompt,
            }
        ],
        "temperature": temperature,
        "max_completion_tokens": max_completion_tokens,
    }


    # noneを受け付ける既存のQwenモデルだけに指定する。
    if GROQ_MODEL == "qwen/qwen3.8-27b":
        request_params["reasoning_effort"] = "none"

    # ==========================================
    # JSON形式が必要な場合
    # ==========================================
    if json_schema is not None:
        request_params["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "dialogue_analysis",
                "strict": True,
                "schema": json_schema,
            },
        }
    elif json_mode:
        request_params["response_format"] = {
            "type": "json_object"
        }


    # Groq API呼び出し全体の時間を計測する
    import time

    api_start = time.perf_counter()

    try:
        with Span('groq.request', api='groq') as measurement:
            response = client.chat.completions.create(**request_params)
            usage_timings = getattr(response, 'usage', None)
            measurement.record_timings(queue_seconds=getattr(usage_timings, 'queue_time', None),
                prompt_seconds=getattr(usage_timings, 'prompt_time', None),
                inference_seconds=getattr(usage_timings, 'completion_time', None),
                server_total_seconds=getattr(usage_timings, 'total_time', None))
    except Exception as e:
        if json_schema is not None:
            raise RuntimeError(
                f"Groqの構造化出力に失敗しました（モデル: {GROQ_MODEL}）。"
                "モデルのJSON Schema対応とAPIのエラー内容を確認してください。"
                f" 詳細: {e}"
            ) from e
        raise

    if json_schema is not None and (
        not response.choices or response.choices[0].finish_reason != "stop"
    ):
        raise RuntimeError("Groqの応答が正常に完了していません。出力上限などを確認してください。")

    print(
        f"【Groq】API呼び出し実時間："
        f"{time.perf_counter() - api_start:.2f}秒"
    )
    # AIのトークン使用量を確認する
    usage = response.usage

    print(f"【Groq】モデル：{GROQ_MODEL}")
    print(f"【Groq】入力トークン：{getattr(usage, 'prompt_tokens', None)}")
    print(f"【Groq】出力トークン：{getattr(usage, 'completion_tokens', None)}")
    print(f"【Groq】合計トークン：{getattr(usage, 'total_tokens', None)}")

    # Groq側の処理時間を確認する
    timings = getattr(usage, "prompt_time", None)
    completion_time = getattr(usage, "completion_time", None)
    queue_time = getattr(usage, "queue_time", None)
    total_time = getattr(usage, "total_time", None)

    print(f"【Groq】入力処理時間：{timings}秒")
    print(f"【Groq】出力生成時間：{completion_time}秒")
    print(f"【Groq】待機時間：{queue_time}秒")
    print(f"【Groq】サーバー処理時間：{total_time}秒")

    content = (
        response
        .choices[0]
        .message
        .content
    )

    if not content:
        raise RuntimeError(
            "Groqから空の応答が返されました。"
        )

    return content.strip()
