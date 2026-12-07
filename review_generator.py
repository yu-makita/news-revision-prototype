from performance_metrics import timed

import json
from llm import call_llm


# 本人の選択・補足から、確認用の意見文章を生成する関数
@timed('values.individual.hypotheses')
# 処理内容を変更せず所要時間を計測する関数
def generate_review(
    news: dict,
    selected_opinion_id: str,
    selected_opinion_text: str,
    correction_text: str,
    prediction: dict,
    speech_style_id: str | None = None,
    opinion_candidates: dict | None = None,
) -> dict:

    correction_text = correction_text.strip()

    # 補足がない場合は、本人の選択した意見をそのまま使用する
    if not correction_text:
        user_opinion = selected_opinion_text

    # 「該当する意見がない」場合は、自由記述をそのまま使用する
    elif selected_opinion_id == "none":
        user_opinion = correction_text

    # 選択した意見と補足がある場合のみAIで統合する
    else:
        opinion_prompt = f"""
あなたは、ユーザー本人の意見を文章として整理するAIです。

【選択した意見】
{selected_opinion_text}

【本人が入力した補足・訂正】
{correction_text}

2つの内容を統合し、自然な日本語の意見文を作成してください。

【ルール】
- 使用できる情報は、今回の「選択した意見」と「本人が入力した補足・訂正」だけ。
- 本人が述べていない意見、理由、事実、価値観を追加しない。背景や具体例も補わない。
- 補足が元の意見を修正している場合は、補足を優先する。
- 本人の主張・判断・ニュアンス、否定・肯定、留保条件、確信の程度を保持する。
- 追加するのは文をつなぐために必要な表現だけとし、口調や性格を本人らしく推測して書き換えない。
- 2つの文章を、意味と情報を落とさず一つの自然な意見文にまとめる。
- 意見文だけを出力する。
"""
        user_opinion = call_llm(
            opinion_prompt,
            json_mode=False,
            temperature=0.2,
            thinking_level="minimal",
        ).strip()

        if not user_opinion:
            raise RuntimeError("本人の意見文を生成できませんでした。")

    # AIの予測と本人の意見の違いを分析する
    predicted_id = prediction["predicted_opinion_id"]
    predicted_text = prediction["predicted_opinion_text"]
    tendencies = prediction.get("inferred_tendencies", [])
    prediction_reason = prediction.get("prediction_reason", "")

    analysis_prompt = f"""
あなたは、分身AIの予測と本人の回答を比較するAIです。

【ニュース】
{news.get('title', '')}

【分身AIが予測した意見】
意見{predicted_id}：{predicted_text}

【予測に用いた判断傾向の仮説】
{json.dumps(tendencies, ensure_ascii=False)}

【予測理由】
{prediction_reason}

【本人が選択した意見番号】
{selected_opinion_id}

【本人の意見】
{user_opinion}

【タスク】
分身AIの予測と本人の意見を比較し、
予測時に重視しすぎた判断基準や、
見落としていた可能性のある考え方を推測してください。

【ルール】
- 単なる文章表現の違いと、判断基準の違いを区別する。
- 予測と本人の意見が一致している場合は、無理に違いを作らない。
- 推測した理由を事実として断定しない。
- 本人が確認・訂正するための下書きとして、簡潔に説明する。
- 過去の判断傾向が今回にも当てはまるとは限らない。

【出力形式】
次のJSONのみを返してください。

{{
    "difference_reason": "予測と本人の意見が異なった理由の仮説"
}}
"""

    from opinion_structure import opinion_comparison
    comparison = opinion_comparison(opinion_candidates,predicted_id,selected_opinion_id)
    analysis_prompt += ("\n【候補本文・有効性を検証した位置比較】\n"
        + json.dumps(comparison,ensure_ascii=False)
        + "\nkind=axisの場合だけ主軸距離と方向を利用する。signed_deltaは本人番号−予測番号で、正は右、負は左、0は同位置。"
        "左右の立場と両方の意見本文を参照する。距離が小さいとき表現の違いを過大評価せず、"
        "距離が大きいときは方向性や重視する基準の違いを検討するが、数値だけで価値観の違いを断定しない。"
        "同じ番号や距離0でも本人の補足による意味の修正は無視しない。"
        "kind=axis_alternativeは主軸と別視点、kind=alternative_alternativeは別視点同士の本文の意味を比較する。"
        "8〜10の番号は強弱や段階を表さない。text_only（該当なし・旧形式・フォールバック・候補不明）も含め、"
        "axis以外では番号から数値距離を計算・推測しない。本人の意見・補足を優先し、利用可能な本文だけで分析する。")

    response = call_llm(
        analysis_prompt,
        json_mode=True,
        temperature=0.3,
        thinking_level="medium",
    )

    try:
        result = json.loads(response)
        difference_reason = result["difference_reason"]

        if not isinstance(difference_reason, str):
            raise ValueError("理由が文字列ではありません。")

    except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
        raise RuntimeError("予測のずれの分析に失敗しました。") from e

    # 互換用のspeech_style_idは文章整理に使わず、選択文や統合結果を保持する。
    return {
        "user_opinion": user_opinion,
        "difference_reason": difference_reason,
    }
