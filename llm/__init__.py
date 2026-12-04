import os

from dotenv import load_dotenv


load_dotenv()

LLM_PROVIDER = os.getenv(
    "LLM_PROVIDER",
    "groq",
).lower()


if LLM_PROVIDER == "groq":
    from .groq_client import call_llm as _provider_call

elif LLM_PROVIDER == "ollama":
    from .ollama_client import call_llm as _provider_call

elif LLM_PROVIDER == "gemini":
    from .gemini_client import call_llm as _provider_call

else:
    raise ValueError(
        f"未対応のLLM_PROVIDERです: {LLM_PROVIDER}"
    )


def call_llm(*args, thinking_level=None, **kwargs):
    # Per-request Gemini option. Other providers retain their existing arguments.
    if thinking_level is not None and LLM_PROVIDER == "gemini":
        kwargs["thinking_level"] = thinking_level
    try:
        return _provider_call(*args, **kwargs)
    except Exception:
        # SDK errors may contain request URLs, credentials or prompt fragments.
        raise RuntimeError("AIサービスの処理に失敗しました。時間をおいて再試行してください。") from None
