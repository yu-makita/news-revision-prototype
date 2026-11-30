"""Participant display fields, kept separate from immutable participant IDs."""
FIELDS = ("display_name", "affiliation", "position")
LIMITS = {"display_name": 80, "affiliation": 160, "position": 80}


def profile_fields(profile):
    result = {}
    for key in FIELDS:
        value = profile.get(key)
        value = "" if value is None else value
        if not isinstance(value, str) or len(value.strip()) > LIMITS[key]:
            raise ValueError("プロフィール項目の文字数を確認してください。")
        result[key] = value.strip()
    return result


def age_value(value):
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, int) or isinstance(value, str) and value.strip().isdigit():
        number = int(value)
        return number if 0 <= number <= 130 else None
    return None


def partner_label(user_id, profile):
    def short(value, length):
        text = " ".join(str(value or "").split())
        return text if len(text) <= length else text[:length - 1] + "…"
    name = short(profile.get("display_name"), 24)
    parts = [name or user_id]
    age = age_value(profile.get("age"))
    if age is not None:
        parts.append(f"{age}歳")
    context = " ".join(filter(None, (short(profile.get("affiliation"), 24), short(profile.get("position"), 16))))
    if context:
        parts.append(context)
    return "｜".join(parts) + (f"（{user_id}）" if name else "")


def background_text(profile):
    fields = profile_fields(profile)
    lines = [f"{label}：{fields[key]}" for key, label in (("affiliation", "所属・部署"), ("position", "役職・立場")) if fields[key]]
    return (("【本人が登録した背景情報】\n" + "\n".join(lines) if lines else "") +
            "\n年齢・所属・役職は背景情報だけで、本人が提供した経験・知識とは区別する。"
            "属性から価値観・判断基準を決めつけず、経験していない業務や専門知識を補わない。"
            "話題に必要な範囲だけ参照し、本人の具体的な意見・訂正・確認済み価値観を優先する。")
