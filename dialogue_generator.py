# -*- coding: utf-8 -*-
"""
分身AI対話生成エンジンモジュール。
2人のユーザーデータ、過去の意見・価値観記憶、および対話中の訂正内容に基づいて、
1クリックごとに次の1発言（2〜4文）を生成する。
"""
from performance_metrics import timed

import time
import textwrap
import json
from llm import call_llm
from correction_types import (correction_type, input_kind, effective_message_text, latest_session_corrections)


# Geminiの対話本文とは別に内部推論を含むAPI出力予算を確保する関数
def dialogue_api_token_budget(text_tokens):
    import llm
    if llm.LLM_PROVIDER == 'gemini':
        from llm.gemini_client import GEMINI_MODEL
        if GEMINI_MODEL.removeprefix('models/') == 'gemini-3.6-flash':
            return max(text_tokens,2048)
    return text_tokens


# 1発言を生成する関数
@timed('dialogue.generate_turn')
# 処理内容を変更せず所要時間を計測する関数
def generate_dialogue_turn(
    speaker_user_id: str,
    speaker_persona: dict,
    topic_data: dict,
    messages: list[dict],
    session_corrections: list[dict],
    max_output_tokens: int = 300,
    temperature: float = 0.4,
    history_limit: int = 6,
    speech_style_id: str | None = None,
    evaluation_turn_instruction: str | None = None,
) -> dict:
    """
    発言者のペルソナ情報、話題、対話履歴、および本人の訂正履歴をもとに次の1発言を生成する。

    Args:
        speaker_user_id: 現在発言するユーザーのID
        speaker_persona: 発言者のプロフィール・Pinecone記憶（話題特化＋話題横断）
        topic_data: 話題内容（{"type": "news"|"free", "title": ..., "text": ...}）
        messages: これまでの全発言履歴リスト
        session_corrections: 対話中に本人が行った全訂正リスト（履歴の古さに関わらず全件保持）
        max_output_tokens: LLMの最大出力トークン数（設定可能）
        temperature: 生成のサンプリング温度
        history_limit: プロンプトに渡す直近の対話履歴件数（直近数件に絞り込み）

    Returns:
        dict: {
            "content": str,               # 生成された発言テキスト
            "llm_elapsed": float,         # LLM呼び出し単体の所要時間（秒）
            "total_elapsed": float,       # 処理全体の所要時間（秒）
        }
    """
    total_start_time = time.perf_counter()

    # 1. 話題テキストの整理
    topic_type = topic_data.get("type", "free")
    if topic_type == "news":
        title = topic_data.get("title", "")
        summary = topic_data.get("summary", "")
        topic_text = f"【ニュース記事】\nタイトル: {title}\n概要: {summary}"
    else:
        topic_text = f"【対話テーマ】\n{topic_data.get('text', '')}"

    # 2. 発言者のペルソナテキストの構築
    profile = speaker_persona.get("profile", {})
    big5 = profile.get("big5", {}) if isinstance(profile, dict) else {}
    interests_str = ", ".join(profile.get("interests", [])) if isinstance(profile, dict) else ""

    profile_text = (
        f"年代: {profile.get('age', '不明')}\n"
        f"職業: {profile.get('occupation', '不明')}\n"
        f"居住地: {profile.get('prefecture', '不明')}\n"
        f"興味分野: {interests_str or '特になし'}\n"
        f"性格特性(Big Fiveスコア): 外向性={big5.get('extraversion', '-')}, "
        f"協調性={big5.get('agreeableness', '-')}, 誠実性={big5.get('conscientiousness', '-')}, "
        f"情緒性={big5.get('emotionality', '-')}, 開放性={big5.get('creativity', '-')}"
    )
    from basic_profile import background_text
    profile_text += "\n" + background_text(profile)

    # 過去の話題特化の意見・訂正
    topic_mems = speaker_persona.get("topic_memories", [])
    past_topic_text = (
        "\n---\n".join(topic_mems) if topic_mems else "関連する過去の意見・訂正履歴はありません。"
    )

    # 話題を横断する一般的な価値観・判断傾向
    general_vals = speaker_persona.get("common_values", [])
    individual_vals = speaker_persona.get("individual_values", [])
    individual_values_text = "\n---\n".join(individual_vals) if individual_vals else "関連する確認済み個別価値観はありません。"
    past_values_text = (
        "\n---\n".join(general_vals) if general_vals else "登録された価値観・判断傾向はありません。"
    )

    # 3. 対話中に本人が行った全訂正（要件3：古いという理由で除外せずすべて渡す）
    message_owners = {m["msg_id"]: m.get("speaker_id") for m in messages
                      if m.get("msg_id") and m.get("speaker_id")}
    own_corrections = latest_session_corrections([
        c for c in session_corrections
        if all(c.get(field) in (None, "", speaker_user_id) for field in ("speaker_id", "user_id"))
        and message_owners.get(c.get("msg_id"), speaker_user_id) == speaker_user_id
    ])
    correction_lines = []
    for i, c in enumerate(own_corrections, start=1):
        kind = input_kind(c)
        label = "修正指示（本人の発言文として挿入しない）" if kind == "instruction" else "本人が訂正した発言全文"
        correction_lines.append(f"[訂正{i} / 種類:{correction_type(c)}] {label}: {c.get('correction_text', '')}")
    corrections_prompt_text = "\n".join(correction_lines) or "対話中の訂正はまだありません。"
    style_memory_text = "\n---\n".join(speaker_persona.get("style_instructions", []))
    conversation_notes = "\n".join(
        f"対象参加者:{m.get('speaker_id')} / 種類:{correction_type(m)} / 本人からの修正指示（実際の発言ではない）:{m['correction_text']}"
        for m in messages if m.get("is_corrected") and m.get("correction_text") and input_kind(m) == "instruction"
    )

    # 4. 直近の対話履歴の構築（要件2：訂正がある発言は訂正後の内容を正しい発言として渡す）
    recent_messages = messages[-history_limit:] if messages else []
    if recent_messages:
        dialogue_lines = []
        for msg in recent_messages:
            spk_label = msg.get("speaker_id", "発言者")
            # 訂正された発言は、以降の発言生成では訂正後の内容を正しい発言として扱う（要件2）
            effective_text = effective_message_text(msg)
            dialogue_lines.append(f"{spk_label}: 「{effective_text}」")
        recent_dialogue_text = "\n".join(dialogue_lines)
    else:
        recent_dialogue_text = "（まだ発言はありません。あなたが対話の口火を切ってください）"

    # 5. プロンプトの組み立て
    prompt = textwrap.dedent(
    f"""
    あなたは参加者【{speaker_user_id}】の考え方や価値観を忠実に模倣する分身AIです。
    以下の話題について、相手の発言や会話の流れを踏まえ、あなた自身の立場から次の発言を行ってください。

    {topic_text}

    ===================================================================
    【発言者（{speaker_user_id}）のペルソナ情報（情報の優先順位に従うこと）】
    ===================================================================
    《最優先：対話中に本人が指示した訂正》
    {corrections_prompt_text}
    話し方の修正指示は今後の自分の発言の表現に反映し、指示文自体を本人の発言として引用しないこと。
    【過去の本人の話し方訂正（価値観ではない）】
    {style_memory_text}
    【会話内の修正注記（発言履歴とは区別）】
    {conversation_notes}
    対象参加者の事実・意見の訂正を会話の理解に反映し、相手の話し方指示を自分の性格・話し方として採用しないこと。

    《優先1：本人が過去に明示的に確定・訂正した意見》
    {past_topic_text}

    《優先2：今回の話題に関連する本人確認済み個別価値観》
    {individual_values_text}

    《優先3：本人が別途確認した共通価値観》
    {past_values_text}
    条件や状況が今回と一致しない価値観は強制適用しないこと。
    出典ごとの適用範囲を守り、AIの元発言を本人の意見として扱わないこと。

    《優先4：基本プロフィールおよび性格特性》
    {profile_text}

    ===================================================================
    【直前までの対話履歴（訂正済みの発言は訂正後の内容を反映）】
    ===================================================================
    {recent_dialogue_text}

    ===================================================================
    【発言者の区別に関する重要なルール】
    ===================================================================
    あなたは参加者「{speaker_user_id}」です。
    対話履歴で「{speaker_user_id}」と表示された発言だけが、あなた自身の発言です。
    それ以外のユーザーIDによる発言は、すべて相手の発言です。

    相手の発言や意見を、自分が過去に発言したものとして扱わないでください。
    自分の発言を訂正・撤回する場合は、実際に自分が発言した内容だけを対象にしてください。
    相手の意見に対しては、相手の立場を正しく理解したうえで返答してください。

    ===================================================================
    【発言生成の要件】
    ===================================================================
    1. 相手の直前の発言を自然に踏まえ、会話がつながるように返答してください。
    2. 本人の訂正、過去の意見、価値観に忠実なスタンスをとってください。
    3. 必ずしも対立する必要はなく、共感・同意、部分的な賛同、
       疑問、別視点の提示など、自然な人間同士の議論を展開してください。
    4. 1回の発言は原則2〜3文、100〜150文字程度を目安としてください。
       長い説明や複数段落の演説は避け、主張や質問を1〜2点に絞ってください。
    5. 今回の最大出力トークン数は {max_output_tokens} です。
       この上限には内部推論に使用するトークンが含まれる場合があります。
       上限を使い切る必要はありません。
       制限を考慮して発言を短く調整し、文末まで完結させることを優先してください。
       上限が小さい場合は1文だけでも構いません。
    6. 毎回結論をまとめようとしたり、長すぎる演説は避けてください。
    7. 発言テキストのみを出力してください。
       話者ラベルや挨拶の前置きは不要です。
    """
).strip()

    # Include this speaker's expression settings in the same generation request.
    # News/review rendering can continue using the separate conversion function.
    from speech_style import speech_style_prompt
    current_style_overrides = "\n".join(
        c.get("correction_text", "") for c in own_corrections if correction_type(c) == "style")
    style = speech_style_id if speech_style_id is not None else profile.get("speech_style_id")
    prompt += (
        "\n【発言内容と話し方の同時生成】\n"
        "本人の訂正・記憶・価値観と会話の流れから発言内容を決め、最初から次の口調で表現する。"
        "下書きや変換の説明は出力しない。以下の保持対象は根拠となる本人の主張・事実・条件を指す。"
        "話し方を理由に立場、判断理由、否定・肯定、留保条件、確信の程度や情報量を変えない。"
        "本人が提供していない経験・専門知識を作らず、根拠がなければ断定を避ける。\n"
        + speech_style_prompt(style, style_memory_text, current_overrides=current_style_overrides)
    )

    if evaluation_turn_instruction:
        prompt += "\n【評価対話の今回の発言役割】\n" + evaluation_turn_instruction

    api_token_budget = dialogue_api_token_budget(max_output_tokens)
    if api_token_budget != max_output_tokens:
        prompt = prompt.replace(
            f"今回の最大出力トークン数は {max_output_tokens} です。",
            f"発言本文は {max_output_tokens} トークン以内を目安にしてください。")
        prompt = prompt.replace(
            "この上限には内部推論に使用するトークンが含まれる場合があります。",
            "内部推論を含むAPIの総出力予算は別に確保されています。本文を長くする必要はありません。")

    # 6. LLMの呼び出しと所要時間の計測（要件5）
    llm_start_time = time.perf_counter()
    raw_response = call_llm(
        prompt=prompt,
        json_mode=False,
        temperature=temperature,
        max_completion_tokens=api_token_budget,
        thinking_level="low",
    )
    if not isinstance(raw_response, str) or not raw_response.strip():
        raise RuntimeError("対話の発言が空です。もう一度お試しください。")
    print(f"[LLM出力] 上限={max_output_tokens}, 文字数={len(raw_response)}")
    llm_elapsed = time.perf_counter() - llm_start_time

    # 整形（不要な引用符や話者名の除去）
    content = raw_response.strip().strip('"').strip("「").strip("」")
    if content.startswith(f"{speaker_user_id}:") or content.startswith(f"{speaker_user_id}："):
        content = content.split(":", 1)[-1].strip()

    if not content:
        raise RuntimeError("対話の発言が空です。もう一度お試しください。")

    total_elapsed = time.perf_counter() - total_start_time

    return {
        "content": content,
        "llm_elapsed": round(llm_elapsed, 2),
        "total_elapsed": round(total_elapsed, 2),
    }

# 対話中の訂正から最大2件を選び、予測のずれの理由と価値観を推定する関数
@timed('values.individual.extract')
# 処理内容を変更せず所要時間を計測する関数
def analyze_dialogue_corrections(
    topic_data: dict,
    messages: list[dict],
    corrections: list[dict],
    max_items: int = 2,
    current_user_id: str | None = None,
) -> list[dict]:

    if not current_user_id:
        raise ValueError("分析対象の本人のユーザーIDがありません。")
    if type(max_items) is not int or not 1 <= max_items <= 2:
        raise ValueError("分析対象は1〜2件で指定してください。")
    if not corrections:
        return []

    # 同じ発言への複数回の訂正は最後の訂正を採用する
    latest_corrections = {}
    for correction in corrections:
        msg_id = correction.get("msg_id")
        if isinstance(msg_id, str) and msg_id != "initial_opinion":
            latest_corrections[msg_id] = correction

    # 訂正前後の発言と直前の会話を整理する
    candidates = []

    for index, msg in enumerate(messages):
        msg_id = msg.get("msg_id")

        if msg.get("speaker_id") != current_user_id:
            continue

        if msg_id not in latest_corrections:
            continue

        correction = latest_corrections[msg_id]
        if correction_type(correction) != "value":
            continue

        original_text = str(msg.get("content", "")).strip()
        corrected_text = str(correction.get("correction_text", "")).strip()

        if not original_text or not corrected_text:
            continue

        if original_text == corrected_text:
            continue

        previous_text = ""

        if index > 0:
            previous_msg = messages[index - 1]

            previous_content = effective_message_text(previous_msg)

            previous_text = (
                f"{previous_msg.get('speaker_id', '')}: "
                f"{previous_content}"
            )

        candidates.append({
            "msg_id": msg_id,
            "original_text": original_text,
            "corrected_text": corrected_text,
            "previous_text": previous_text,
        })

    if not candidates:
        return []

    # 対話テーマを取得する
    if topic_data.get("type") == "news":
        topic_text = (
            f"{topic_data.get('title', '')}\n"
            f"{topic_data.get('summary', '')}"
        )
    else:
        topic_text = topic_data.get("text", "")

    # LLMに渡す訂正候補を整理する
    candidates_text = json.dumps(
        candidates,
        ensure_ascii=False,
        indent=2,
    )

    prompt = textwrap.dedent(
        f"""
        あなたは、本人の訂正行動から価値観や判断傾向を分析する研究用AIです。

        以下は、本人を模倣した分身AIの発言と、
        本人が実際に行った訂正の記録です。

        【対話テーマ】
        {topic_text}

        【訂正候補】
        {candidates_text}

        【分析手順】
        1. 訂正候補から、価値観や判断傾向の違いが
           特に表れているものを最大{max_items}件選んでください。
        2. 単なる誤字修正や表現の微調整よりも、
           意見・判断基準・重視する要素が変わった訂正を優先してください。
        3. 選んだ訂正について、なぜ分身AIの予測が
           本人の考えとずれたのかを推定してください。
        4. その訂正から推測できる本人の価値観・判断傾向を
           最大2個の仮説として提示してください（根拠が弱い場合は0個）。

        【重要な注意事項】
        - 本人の訂正内容を最も重要な根拠としてください。
        - AIの元の発言を本人の意見と混同しないでください。
        - 価値観は確定した事実ではなく仮説として記述してください。
        - 一度の訂正から本人の人格全体を断定しないでください。
        - 根拠が弱い場合は、無理に仮説を生成しないでください。
        - msg_id、original_text、corrected_textは入力の値をそのまま使用してください。
        - 入力に存在しない訂正を作らないでください。

        -【出力形式】
        分析結果は、指定されたJSON Schemaに従って出力してください。
        最上位は "results" を持つオブジェクトです。

        "results" には最大{max_items}件の分析結果を格納してください。

        各分析結果には、以下の項目を含めてください。

        - msg_id：訂正対象の発言ID
        - original_text：AIが生成した元の発言
        - corrected_text：本人が訂正した発言
        - difference_reason：予測がずれた理由の推定
        - inferred_tendencies：価値観・判断傾向の仮説（最大2件）

        JSON以外の文章は出力しないでください。
        """
    ).strip()

    # 対話分析結果の出力形式を厳密に指定する
    analysis_schema = {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "msg_id": {"type": "string", "enum": [c["msg_id"] for c in candidates]},
                        "original_text": {"type": "string"},
                        "corrected_text": {"type": "string"},
                        "difference_reason": {"type": "string"},
                        "inferred_tendencies": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": [
                        "msg_id",
                        "original_text",
                        "corrected_text",
                        "difference_reason",
                        "inferred_tendencies",
                    ],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["results"],
        "additionalProperties": False,
    }

    # JSON Schemaを指定してLLMを呼び出す
    raw_response = call_llm(
        prompt=prompt,
        json_schema=analysis_schema,
        temperature=0.2,
        max_completion_tokens=2500,
        thinking_level="medium",
    )
    
    # JSONを解析し、results配列を取得する
    response_data = json.loads(raw_response)

    if not isinstance(response_data, dict):
        raise ValueError("分析結果がJSONオブジェクトではありません。")

    result = response_data.get("results")

    if not isinstance(result, list):
        raise ValueError("分析結果のresultsが配列ではありません。")

    candidate_map = {
        candidate["msg_id"]: candidate
        for candidate in candidates
    }

    if set(response_data) != {"results"}:
        raise ValueError("分析結果に不正なフィールドがあります。")
    if not 1 <= len(result) <= min(max_items, len(candidates)):
        raise ValueError("分析結果の件数が不正です。再分析してください。")

    validated_results = []
    used_msg_ids = set()
    expected_keys = {
        "msg_id", "original_text", "corrected_text",
        "difference_reason", "inferred_tendencies",
    }
    for item in result:
        if not isinstance(item, dict) or set(item) != expected_keys:
            raise ValueError("分析結果の項目が不正です。")
        msg_id = item["msg_id"]
        if not isinstance(msg_id, str) or msg_id not in candidate_map:
            raise ValueError(f"存在しない訂正が選択されました: {msg_id}")
        if msg_id in used_msg_ids:
            raise ValueError(f"同じ訂正が重複しています: {msg_id}")
        candidate = candidate_map[msg_id]
        if (item["original_text"] != candidate["original_text"]
                or item["corrected_text"] != candidate["corrected_text"]):
            raise ValueError("分析結果の訂正前後の文章が元データと一致しません。")
        reason = item["difference_reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("予測がずれた理由が不正です。")
        tendencies = item["inferred_tendencies"]
        if (not isinstance(tendencies, list) or len(tendencies) > 2
                or any(not isinstance(t, str) or not t.strip() for t in tendencies)):
            raise ValueError("価値観の仮説は空でない文字列で最大2件にしてください。")
        validated_results.append({
            "msg_id": msg_id,
            "original_text": candidate["original_text"],
            "corrected_text": candidate["corrected_text"],
            "difference_reason": reason.strip(),
            "inferred_tendencies": [t.strip() for t in tendencies],
        })
        used_msg_ids.add(msg_id)
    return validated_results
