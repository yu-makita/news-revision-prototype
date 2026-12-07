"""Versioned opinion data in the existing candidates JSON; no schema migration."""
import re
import unicodedata

VERSION = "axis_v2"


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("意見データに空の文章があります。")
    return value.strip()


def opinion_options(data):
    """The single ID/text mapping used by prediction, selection and saving.

    Legacy rows retain their original 7+3 storage layout, without implying order.
    """
    primary = data.get("gradient_opinions", [])
    alternatives = data.get("alternative_perspectives", [])
    if not isinstance(primary, list) or not isinstance(alternatives, list) or len(primary) != 7 or len(alternatives) != 3:
        raise ValueError("意見候補が10個揃っていません。")
    return {str(i): _text(text) for i, text in enumerate(
        primary + [item.get("opinion") if isinstance(item, dict) else None for item in alternatives], 1)}


def _distinct(values):
    normalized = [re.sub(r"[\s。、！!？?]", "", unicodedata.normalize("NFKC", v)) for v in values]
    return len(set(normalized)) == len(normalized)


def validate_question(question):
    """Reject obvious noun phrases; semantic checks remain model self-checks."""
    question = _text(question)
    if (not re.search(r"(?:か[？?]?|(?:たい|よい|いい|思う|考える|べき|必要|どちら)[？?])$", question)
            or len(re.findall(r"[？?]", question)) > 1
            or "。" in question.rstrip("。")
            or re.search(r"について[、\s]*どう(?:思|考)", question)):
        raise ValueError("中心論点は具体的な判断を尋ねる1つの質問文にしてください。")


def validate_generated(data, *, check_question=False):
    """Structural/duplicate checks plus a required model self-check of semantics."""
    if not isinstance(data, dict) or data.get("generation_version") != VERSION or type(data.get("is_fallback")) is not bool:
        raise ValueError("意見の生成方式が不正です。")
    _text(data.get("main_issue"))
    # Apply new generation requirements only to fresh output. Saved v2/legacy
    # candidates keep their original UI eligibility and are never rewritten.
    if check_question:
        validate_question(data["main_issue"])
        checks = data.get("self_check", {})
        required = ("question_natural",) if data["is_fallback"] else ("question_natural", "question_aligned")
        if not isinstance(checks, dict) or any(checks.get(k) is not True for k in required):
            raise ValueError("質問文と意見の整合性を確認できませんでした。")
    options = opinion_options(data)
    if not _distinct(list(options.values())):
        raise ValueError("意見候補が重複しています。")
    if not data["is_fallback"]:
        left, right = _text(data.get("left_label")), _text(data.get("right_label"))
        if not _distinct([left, right]):
            raise ValueError("両端の立場が同じです。")
        if data.get("axis_positions") != list(range(1, 8)) or any(type(p) is not int for p in data["axis_positions"]):
            raise ValueError("主軸の位置が不正です。")
        perspectives = [_text(item.get("perspective")) for item in data["alternative_perspectives"]]
        if not _distinct(perspectives):
            raise ValueError("別視点が重複しています。")
        checks = data.get("self_check", {})
        if not isinstance(checks, dict) or any(checks.get(k) is not True for k in ("natural_axis", "ordered", "distinct")):
            raise ValueError("意見の順序・相違の確認が完了していません。")
    elif data.get("axis_positions") != [] or data.get("left_label") != "" or data.get("right_label") != "":
        raise ValueError("独立した意見形式に主軸情報が含まれています。")
    if data.get("opinion_ids") != [str(i) for i in range(1, 11)]:
        raise ValueError("意見番号が不正です。")
    return data


def uses_axis(data):
    try:
        validate_generated(data)
        return data["is_fallback"] is False
    except (ValueError, TypeError, KeyError):
        return False


def opinion_location(data, opinion_id):
    if uses_axis(data):
        number = int(opinion_id)
        return {"kind": "axis" if number <= 7 else "alternative", "position": number if number <= 7 else None}
    return {"kind": "independent", "position": None}


# 候補の主軸が有効な場合だけ予測から本人回答への方向と距離を計算する関数
def opinion_comparison(data, predicted_id, selected_id):
    data = data if isinstance(data,dict) else {}
    predicted_id, selected_id = str(predicted_id), str(selected_id)
    try:
        options = opinion_options(data)
    except (ValueError,TypeError,KeyError,AttributeError):
        options = {}
    result = {'kind':'text_only','predicted_id':predicted_id,'selected_id':selected_id,
              'opinions':options,'absolute_distance':None,'signed_delta':None,'direction':None}
    if not uses_axis(data) or predicted_id not in options or selected_id not in options:
        return result
    predicted, selected = int(predicted_id), int(selected_id)
    result.update(left_label=data['left_label'],right_label=data['right_label'],
                  predicted_kind='axis' if predicted<=7 else 'alternative',
                  selected_kind='axis' if selected<=7 else 'alternative')
    if predicted<=7 and selected<=7:
        delta = selected-predicted
        result.update(kind='axis',absolute_distance=abs(delta),signed_delta=delta,
                      direction='right' if delta>0 else 'left' if delta<0 else 'same')
    else:
        result['kind']='alternative_alternative' if predicted>=8 and selected>=8 else 'axis_alternative'
    return result
