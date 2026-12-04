import json
import re

from llm import LLM_PROVIDER, call_llm
from news_fetcher import fetch_article_text_for_news


def _summary_failure(code, expected, received=None):
    # Only fixed diagnostic codes and counts: never log prompts or model output.
    print(json.dumps({"event": "news_summary_failure", "stage": code,
                      "expected_count": expected, "received_count": received}))
    return ValueError(f"AI要約の検証に失敗しました: {code}")


# 記事本文から不要な写真キャプションや記号を除去する最小限の前処理
def _clean_article_text(text: str) -> str:
    if not text:
        return ""
    # 【写真】や［写真］から行末までのキャプション行を除去
    cleaned = re.sub(r"[【［(\[]写真[】］)\]].*?(?=\n|$)", "", text)
    # ◆、◇、▼、▲、■、★ などの装飾記号を除去
    cleaned = re.sub(r"[◆◇▼▲■★]", "", cleaned)
    # 連続する空行をまとめる
    cleaned = re.sub(r"\n\s*\n", "\n", cleaned)
    return cleaned.strip()


# 記事の本文を取得する関数
def fetch_all_article_texts(news_list):
    for news in news_list:
        try:
            fetch_article_text_for_news(news)
        except Exception as e:
            print(f"本文取得失敗: {news.get('title')} / {e}")
            news["article_text"] = None

    return news_list


# 記事をまとめてAI要約する関数
def summarize_news_batch(news_list):
    if not news_list:
        return news_list

    articles = []

    for number, news in enumerate(news_list, start=1):
        raw_text = (
            news.get("article_text")
            or news.get("summary")
            or ""
        )
        articles.append({
            "number": number,
            "title": news.get("title", ""),
            "article_text": _clean_article_text(raw_text),
        })

    prompt = f"""
以下のニュース記事を、それぞれ独立して要約してください。

【目的】
ユーザーが元の記事を読まなくても、ニュースの内容を理解できる要約を作成する。

【要約の条件】
- 各記事について、100〜150字程度を目安として要約する。厳密な文字数制限よりも、文章が自然に完結することを最優先とする。
- 文章は途中で絶対に途切れさせず、文末は必ず「。」で完結させること。「〜し、」「〜で」「〜と」などの接続助詞や、名詞・助詞の途中で文を終わらせない。
- 何が起きたのか、背景や経緯、現在の状況を具体的に説明する。
- 重要な人物、組織、数値、出来事は可能な限り残す。
- 「【写真】」などの写真説明・キャプション情報や、「◆」「◇」などの記号は要約に含めない。
- 文字数を数えたり、「（19字）」などの注釈を付けたりしない。
- 要約の作成過程や説明は出力しない。
- 記事にない情報を追加しない。
- 異なる記事の情報を混ぜない。
- 元の記事の情報が少ない場合は、無理に内容を補わない。
- 明確な争点がない記事に、無理に争点を作らない。
- 全記事について回答し、numberを変更しない。

【ニュース記事一覧】
{json.dumps(articles, ensure_ascii=False)}

【出力形式】
次のJSON形式のみを返してください。

{{
  "articles": [
    {{
      "number": 1,
      "summary": "記事の出来事・背景・経緯を説明する自然な日本語の要約",
      "main_issue": "中心的な争点。なければ空文字"
    }}
  ]
}}

numberには、入力記事の1から{len(news_list)}までの番号を指定してください。
全{len(news_list)}記事について、重複なく回答してください。
"""

    schema = {
        "type": "object",
        "properties": {"articles": {
            "type": "array", "minItems": len(news_list), "maxItems": len(news_list),
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "integer", "minimum": 1, "maximum": len(news_list)},
                    "summary": {"type": "string"},
                    "main_issue": {"type": "string"},
                },
                "required": ["number", "summary", "main_issue"],
            },
        }},
        "required": ["articles"],
    }
    try:
        response = call_llm(
            prompt,
            json_mode=True,
            temperature=0.2,
            thinking_level="minimal",
            **({"json_schema": schema} if LLM_PROVIDER == "gemini" else {}),
        )
    except Exception:
        _summary_failure("llm_response", len(news_list))
        raise

    try:
        data = json.loads(response)
    except (ValueError, TypeError):
        raise _summary_failure("json_parse", len(news_list)) from None
    if not isinstance(data, dict):
        raise _summary_failure("root_object", len(news_list))
    results = data.get("articles")

    if not isinstance(results, list):
        raise _summary_failure("articles_list", len(news_list))

    result_map = {}

    for item in results:
        if not isinstance(item, dict):
            raise _summary_failure("article_object", len(news_list), len(results))

        number = item.get("number")
        summary = item.get("summary")

        if type(number) is not int:
            raise _summary_failure("number_type", len(news_list), len(results))
        if not 1 <= number <= len(news_list):
            raise _summary_failure("number_range", len(news_list), len(results))
        if number in result_map:
            raise _summary_failure("number_duplicate", len(news_list), len(results))
        if not isinstance(summary, str) or not summary.strip():
            raise _summary_failure("summary_empty_or_type", len(news_list), len(results))

        result_map[number] = item

    if len(result_map) != len(news_list):
        raise _summary_failure("article_count", len(news_list), len(result_map))

    # 番号を使って元の記事にAI要約を対応付ける
    for number, news in enumerate(news_list, start=1):
        item = result_map[number]

        news["ai_summary"] = item["summary"].strip()
        news["main_issue"] = item.get("main_issue") or ""

    return news_list


# 本文取得と一括要約を実行する関数
def prepare_news_summaries(news_list):
    fetch_all_article_texts(news_list)

    try:
        summarize_news_batch(news_list)

    except Exception as e:
        raise RuntimeError(
            f"AI一括要約に失敗しました: {e}"
        ) from e

    return news_list
