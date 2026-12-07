from performance_metrics import timed
# -*- coding: utf-8 -*-

import json

from llm import call_llm
from news_fetcher import fetch_article_text_for_news
from pinecone_client import search_memories
from database import get_user
from value_rag import fetch_value_rag

# 保存済みの記事本文を優先して取得する関数
def get_article_text(news: dict) -> str:
    article_text = news.get("article_text")

    if isinstance(article_text, str) and article_text.strip():
        return article_text.strip()

    news_with_text = fetch_article_text_for_news(news.copy())
    article_text = news_with_text.get("article_text")

    if not isinstance(article_text, str) or not article_text.strip():
        raise RuntimeError("記事本文を取得できませんでした。")

    return article_text.strip()


# ==========================================
# 記事本文から詳細な要約を生成する関数
# ==========================================
@timed('news.summarize')
# 処理内容を変更せず所要時間を計測する関数
def generate_article_summary(
    news: dict,
) -> str:

    title = news.get(
        "title",
        "",
    )

    article_text = get_article_text(
        news
    )

    rss_summary = news.get(
        "summary",
        "",
    )

    prompt = f"""
以下のニュース記事を要約してください。

【記事タイトル】
{title}

【記事本文】
{article_text}

【RSS要約】
{rss_summary}

【要件】
- 記事全体の内容が分かるように、十分な情報量を含める。
- 主要な出来事だけでなく、その背景、経緯、具体的な内容、今後の予定など、記事内の重要な情報をできるだけ落とさずまとめる。
- ユーザーが元記事を読まなくても、ニュースの全体像を把握できる程度の要約にする。
- 目安として10〜15文程度、300〜400字程度とする。記事の重要な情報を簡潔にまとめる。
- 記事本文またはRSS要約に書かれていない情報を追加しない。
- 意見や評価を勝手に加えない。
- 要約本文だけを返す。見出しや前置きは不要。
"""

    summary = call_llm(
        prompt,
        json_mode=False,
        temperature=0.2,
        max_completion_tokens=900,
        thinking_level="minimal",
    )

    if not summary:
        raise RuntimeError(
            "記事要約を生成できませんでした。"
        )

    return summary.strip()


# ==========================================
# ニュースから10個の意見候補を生成する関数
# ==========================================
@timed('opinions.generate_ten')
# 処理内容を変更せず所要時間を計測する関数
def generate_opinion_candidates(
    news: dict,
) -> dict:

    title = news.get(
        "title",
        "",
    )

    if not title:
        raise RuntimeError(
            "記事タイトルを取得できませんでした。"
        )

    article_text = get_article_text(
        news
    )

    from opinion_structure import validate_generated

    context = f"記事タイトル：{title}\n記事本文：{article_text}"
    specification = """
一般の読者が選べる、簡潔で自然な日本語の意見を生成する。記事にない事実は作らない。
中心論点は人によって判断が分かれる問いを1つに絞る。
main_issueは一般の人がそのまま答えられる、具体的な判断を求める自然な日本語の疑問文にする。
原則1文、40〜60文字を目安に自然さを優先する。記事を詳しく読まなくても意味が伝わるようにする。
抽象的な名詞句・論文の題名・難しい熟語を避け、「〜についてどう思いますか？」だけに頼らない。
例：「限定商品の購入価値」ではなく「期間限定の商品を積極的に買いたいと思いますか？」。
例：「AI証明の受容可能性」ではなく「AIの証明を人間が完全に理解していなくても解決と認めてよいと思いますか？」。
例：「経済合理性と安全性のトレードオフ」ではなく「多少コストがかかっても、安全性が確認されるまで新技術の導入は待つべきだと思いますか？」。
複数の論点を詰め込まず、好み・価値観・判断基準を問う。特定の回答へ誘導せず、記事にない前提を加えない。
自然な一次元の軸が成立する場合だけ、記事固有の対立する立場を短い左右ラベルで定義し、
主軸7件を左から右へ一方向に並べる。賛否に限らず重視する基準・慎重さでもよい。
1は左端、2は左寄り、3はやや左寄り、4は自然な中間位置、5はやや右寄り、6は右寄り、7は右端。
4を無理に中立にしない。極端な言葉で誘導しない。単に「少し・かなり」だけを変えない。
隣接する判断条件・許容範囲に明確な違いを持たせ、途中で方向を逆転させない。
別視点3件は記事に関連し、主軸とも互いとも異なる問いから1件ずつ作る。段階化しない。
生成後、1→7の順序・隣接する意見の違い・全10件の重複を自己チェックする。
さらに質問として自然で具体的かを確認し、question_naturalに結果を記載する。
左右のラベルと主軸7件がすべてその同じ質問への回答であり、1から7へ判断が一方向に変わるか確認し、question_alignedに記載する。
例：「積極的に買いたいと思いますか？」なら左端は「積極的には買わない」、右端は「積極的に買いたい」と対応させる。
質問が不自然、または両端・7段階と整合しなければ、質問と意見を一緒に作り直してから出力する。
自然な軸がない、または順序を確認できない場合はis_fallbackをtrueにし、独立した10意見を作る。
その場合も保存互換のため最初の7件をgradient_opinions、残り3件をalternative_perspectivesに格納する。
フォールバックではleft_label/right_labelを空文字、axis_positionsを空配列とする。
JSONのみ出力する。形式：
{
 "generation_version":"axis_v2", "is_fallback":false,
 "main_issue":"具体的な判断を求める自然な質問文ですか？", "left_label":"左端の立場", "right_label":"右端の立場",
 "axis_positions":[1,2,3,4,5,6,7], "opinion_ids":["1","2","3","4","5","6","7","8","9","10"],
 "gradient_opinions":["意見1","意見2","意見3","意見4","意見5","意見6","意見7"],
 "alternative_perspectives":[{"perspective":"視点8","opinion":"意見8"},{"perspective":"視点9","opinion":"意見9"},{"perspective":"視点10","opinion":"意見10"}],
 "self_check":{"natural_axis":true,"ordered":true,"distinct":true,"question_natural":true,"question_aligned":true}
}
"""
    try:
        response = call_llm(context + "\n" + specification, json_mode=True, temperature=0.7, thinking_level="low")
        return validate_generated(json.loads(response), check_question=True)
    except (ValueError, TypeError, KeyError):
        # Never turn malformed/unordered output into an axis by assigning numbers.
        fallback_prompt = (context + "\n" + specification +
            "\n今回は必ずis_fallback=trueとして独立した10件を生成し直す。軸・段階順序を主張しない。")
        try:
            result = json.loads(call_llm(fallback_prompt, json_mode=True, temperature=0.5, thinking_level="low"))
            result = validate_generated(result, check_question=True)
            if result["is_fallback"] is not True:
                raise ValueError("独立した意見形式ではありません。")
            return result
        except (ValueError, TypeError, KeyError) as exc:
            raise RuntimeError("意見候補を生成できませんでした。再試行してください。") from exc


# 過去の意見履歴から判断傾向を推測し、今回の意見を予測する関数
@timed('opinions.predict')
# 処理内容を変更せず所要時間を計測する関数
def predict_user_opinion(user_id: str, news: dict, opinion_candidates: dict) -> dict:
    title = news.get("title", "")
    summary = news.get("summary", "")
    main_issue = opinion_candidates.get("main_issue", "")

    from opinion_structure import opinion_options, opinion_location, uses_axis
    options = opinion_options(opinion_candidates)
    opinions = list(options.values())
    axis_context = "独立した10件の意見です。番号は段階を意味しません。"
    if uses_axis(opinion_candidates):
        axis_context = (f"1〜7は左から右への主軸、8〜10は独立した別視点です。\n"
            f"左端：{opinion_candidates['left_label']} / 右端：{opinion_candidates['right_label']}")

    numbered_opinions = "\n".join(
        f"{i}. {opinion}"
        for i, opinion in enumerate(opinions, start=1)
    )

    # 今回の記事と争点に関連する過去の意見を検索する
    query_text = (
        f"記事タイトル：{title}\n"
        f"記事概要：{summary}\n"
        f"中心争点：{main_issue}"
    )

    rag = fetch_value_rag(user_id, query_text)
    memory_texts = rag["topic_memories"]
    has_history = bool(memory_texts)
    feedback_texts = rag["individual_values"] + rag["common_values"]
    past_memories = "\n\n---\n\n".join(memory_texts) or "過去の意見履歴はありません。"
    past_feedback = ("【今回の状況に関連する確認済み個別価値観】\n"
        + "\n---\n".join(rag["individual_values"])
        + "\n【本人が独立に確認した共通価値観】\n" + "\n---\n".join(rag["common_values"])
        + "\n具体的な本人の意見を優先し、状況・条件が異なる価値観を強制適用しないこと。")

    # Google Sheetsからユーザーの基本情報を取得する
    user_profile = get_user(user_id)

    if user_profile is None:
        profile_text = "基本情報は登録されていません。"
    else:
        big5 = user_profile.get("big5", {})

        profile_text = (
            f"年齢：{user_profile.get('age')}\n"
            f"職業：{user_profile.get('occupation')}\n"
            f"居住都道府県：{user_profile.get('prefecture')}\n"
            f"興味・関心：{', '.join(user_profile.get('interests', []))}\n"
            "Big Five（登録されたスコア）：\n"
            f"外向性：{big5.get('extraversion')}\n"
            f"協調性：{big5.get('agreeableness')}\n"
            f"誠実性：{big5.get('conscientiousness')}\n"
            f"情緒性：{big5.get('emotionality')}\n"
            f"開放性・創造性：{big5.get('creativity')}"
        )


    from basic_profile import background_text
    if user_profile:
        profile_text += "\n" + background_text(user_profile)

    # 過去の履歴から判断傾向の仮説を作り、意見を予測する
    

    prompt = f"""
あなたは、ユーザーの考え方を再現する分身AIです。
過去の回答や基本情報から判断傾向を推測し、新しいニュースに対する意見を予測してください。

【今回のニュース】
タイトル：{title}
概要：{summary}
中心争点：{main_issue}

【意見候補（1〜10）】
{axis_context}
{numbered_opinions}


【過去の意見・訂正履歴（RAG検索結果）】
{past_memories}

【話題に関連する個別価値観と本人確認済み共通価値観】
{past_feedback}

【基本情報（補助情報）】
{profile_text}

【タスク】
以下の順番で考えてください。

1. 判断傾向の仮説生成
ユーザーが判断時に重視する価値観や基準を最大3つ推測する。
過去の意見・訂正履歴があれば、それを最も重視する。
今回と異なる話題でも共通する判断基準がないか検討する。
履歴が少ない場合は、基本情報やBig Fiveから暫定的な仮説を立ててもよい。

2. 意見の予測
推測した判断傾向を今回のニュースに当てはめ、
10個の候補からユーザーが最も選びそうな意見を1つ選ぶ。
その理由を、過去の回答や判断傾向の仮説に結びつけて説明する。


【本人確認済み価値観の扱い方】
- 個別価値観は、その記録の状況において本人が支持・記述した文章である。
- 共通価値観は、複数の根拠からAIが抽出した後、本人が別途確認した文章である。
- 本人が修正した場合は修正原文を使い、修正前のAI仮説を補って復元しない。
- 過去の具体的意見を個別価値観より優先し、個別価値観を共通価値観より優先する。
- 適用条件が未特定の記録を、全状況で成立する特徴へ一般化しない。

【記憶の利用に関する注意】
- RAGで取得した履歴は、今回のニュースに関連する過去の記憶の一部であり、全履歴ではない。
- 本人が直接述べた意見・訂正と、AIが生成した仮説・分析を区別する。
- 「本人の差分フィードバック」はAIの推測とは別の本人入力であり、その状況の解釈では本人の明示的な補足を優先する。
- 選択カテゴリしかない場合は分類情報の範囲だけを参照し、具体的な価値観や判断条件を創作しない。
- 「特にない・わからない」や未選択はAI推測の承認ではない。AIの差分文章を本人の確定した価値観として採用しない。
- 本人フィードバックも状況に結び付けて扱い、別のニュースに無条件に適用しない。
- AIが過去に生成した仮説や予測のずれの分析を、本人が明言した価値観として扱わない。
- 本人の評価・訂正がある場合は、元のAI仮説よりも本人の回答を優先する。
- 今回のニュースと過去の履歴の関連性を検討し、無理に判断傾向を当てはめない。


【推測のルール】
- 過去の実際の回答を最も重視する。
- Big Fiveや職業・関心などの基本情報は、関連する場合のみ補助的に使う。
- Big Fiveのスコアだけで価値観や賛否を決めつけない。
- 過去の回答と基本情報が矛盾する場合は、実際の回答を優先する。
- 少数の回答から価値観を断定せず、仮説として扱う。
- 過去の回答と今回の話題の違いを考慮し、無理に共通点を作らない。
- 過去の回答がない場合でも、基本情報から暫定的な判断傾向を推測してよい。
- 根拠が弱い場合は、予測理由に不確実性を明記する。

【判断傾向の仮説に関する重要ルール】
- inferred_tendenciesには、ユーザーの価値観・判断基準・考え方についての具体的な仮説だけを含める。
- 「過去の回答履歴がない」「情報が不足している」「判断傾向を推測できない」など、AIの分析状況を説明する文章は絶対に含めない。
- 「履歴がないため推測が難しい」といった説明も、価値観の仮説として出力しない。
- 各仮説は、ユーザー本人が「合っている・一部合っている・違う・判断できない」で評価できる内容にする。
- 仮説は「〇〇を重視する傾向がある」「〇〇を判断基準とする可能性がある」など、具体的な判断傾向として表現する。
- 仮説の数を無理に3つ揃える必要はない。具体的な仮説が生成できなければ空配列にする。
- 情報不足や予測の不確実性について説明する必要がある場合は、inferred_tendenciesではなくprediction_reasonに記載する。

【出力形式】
以下のJSONのみを出力する。

{{
    "inferred_tendencies": [
        "ユーザーの具体的な判断傾向に関する仮説1",
        "ユーザーの具体的な判断傾向に関する仮説2"
    ],
    "predicted_opinion_id": 1,
    "prediction_reason": "判断傾向と過去の回答を踏まえた予測理由"
}}

predicted_opinion_idは1〜10の整数とする。
"""




    response = call_llm(
        prompt,
        json_mode=True,
        temperature=0.3,
        thinking_level="low",
    )

    try:
        result = json.loads(response)
    except (json.JSONDecodeError, TypeError) as e:
        raise RuntimeError("意見予測のJSON解析に失敗しました。") from e

    try:
        raw_id = result["predicted_opinion_id"]
        if type(raw_id) is not int and not (isinstance(raw_id, str) and raw_id in [str(i) for i in range(1, 11)]):
            raise ValueError("意見番号は整数で指定してください。")
        predicted_id = int(result["predicted_opinion_id"])
    except (KeyError, TypeError, ValueError) as e:
        raise RuntimeError("予測した意見番号が不正です。") from e

    if not 1 <= predicted_id <= 10:
        raise RuntimeError("予測した意見番号が1〜10の範囲外です。")

    tendencies = result.get("inferred_tendencies", [])
    reason = result.get("prediction_reason", "")

    if not isinstance(tendencies, list) or not isinstance(reason, str) or not reason.strip():
        raise RuntimeError("意見予測の出力形式が不正です。")

    # 後続の画面表示や保存処理で使える形にする
    return {
        "predicted_opinion_id": str(predicted_id),
        "predicted_opinion_text": options[str(predicted_id)],
        "predicted_location": opinion_location(opinion_candidates, str(predicted_id)),
        "inferred_tendencies": tendencies,
        "prediction_reason": reason,
        "has_history": has_history,
        "retrieved_memory_count": len(memory_texts),
        "retrieved_feedback_count": len(feedback_texts),
    }
