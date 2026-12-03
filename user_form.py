import streamlit as st
from speech_style import render_speech_style_cards
from basic_profile import age_value
from ui_common import inject_custom_css


def render_basic_profile(current=None, *, editing=False):
    current = current or {}
    owner = st.session_state.get("user_id", "") if editing else "new"
    prefix = f"basic_profile_{owner}"
    # Registration fields should not reuse unrelated browser form history.
    autocomplete = None if editing else "off"
    on_change = "rerun" if editing else "ignore"
    st.caption(f"参加者ID：{owner}" if editing else "参加者IDは登録後に発行されます。")
    display_name = st.text_input("氏名・表示名（必須）", value=current.get("display_name") or "",
                                 key=prefix + "_display_name", max_chars=80, placeholder="実名またはニックネーム",
                                 autocomplete=autocomplete, on_change=on_change)
    age_col, affiliation_col, position_col = st.columns([1, 2, 2])
    with age_col:
        age = st.number_input("年齢（任意）", min_value=0, max_value=130, value=age_value(current.get("age")),
                              step=1, format="%d", key=prefix + "_age", placeholder="未入力", on_change=on_change)
    with affiliation_col:
        affiliation = st.text_input("所属・部署（任意）", value=current.get("affiliation") or "",
                                     key=prefix + "_affiliation", max_chars=160, placeholder="会社・部署・大学・研究室など",
                                     autocomplete=autocomplete, on_change=on_change)
    with position_col:
        position = st.text_input("役職・立場（任意）", value=current.get("position") or "",
                                  key=prefix + "_position", max_chars=80, placeholder="主任・課長・学生など",
                                  autocomplete=autocomplete, on_change=on_change)
    return {"display_name": display_name.strip(), "age": age, "affiliation": affiliation.strip(), "position": position.strip()}

def show_user_registration_form():
    inject_custom_css()
    st.subheader("新規登録", anchor=False)

    basic = render_basic_profile()

    gender = st.selectbox(
        "性別（任意）",
        ["未選択", "男性", "女性", "その他"],
    )

    occupation_choice = st.selectbox(
        "職業（任意）",
        options=[
            "未選択",
            "製造業",
            "建設業",
            "情報通信（IT・通信・マスコミ）",
            "卸売・小売・流通",
            "金融・保険・不動産",
            "医療・福祉",
            "飲食・宿泊・サービス",
            "教育・公務・団体",
            "学生",
            "専業主婦・主夫",
            "無職・求職中",
            "その他",
            None,
        ],
        format_func=lambda x: "回答しない" if x is None else x,
    )

    if occupation_choice == "その他":
        occupation = st.text_input(
            "職業を入力してください（任意）",
            placeholder="例：フリーランス、農業など",
            key="registration_occupation_text",
            autocomplete="off",
            on_change="ignore",
        )
    else:
        occupation = occupation_choice

    prefectures = [
        "未選択",
        "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県",
        "福島県", "茨城県", "栃木県", "群馬県", "埼玉県", "千葉県",
        "東京都", "神奈川県", "新潟県", "富山県", "石川県", "福井県",
        "山梨県", "長野県", "岐阜県", "静岡県", "愛知県", "三重県",
        "滋賀県", "京都府", "大阪府", "兵庫県", "奈良県", "和歌山県",
        "鳥取県", "島根県", "岡山県", "広島県", "山口県", "徳島県",
        "香川県", "愛媛県", "高知県", "福岡県", "佐賀県", "長崎県",
        "熊本県", "大分県", "宮崎県", "鹿児島県", "沖縄県",
        "海外",
        "回答しない",
    ]

    prefecture = st.selectbox(
        "居住地（任意）",
        prefectures,
    )

    interests = st.multiselect(
        "興味のある分野（任意）",
        [
            "国内",
            "国際",
            "経済",
            "エンタメ",
            "スポーツ",
            "IT・テクノロジー",
            "科学",
            "ライフ",
            "地域",
            "その他",
        ],
    )

    st.subheader("Big Five（任意）", anchor=False)
    st.caption("BIG5-BASICのT得点（0〜100）を入力してください。未回答の場合は空欄にしてください。")

    fields = (("外向性（任意）", "extraversion"), ("協調性（任意）", "agreeableness"),
              ("勤勉性（任意）", "conscientiousness"), ("情動性（任意）", "emotionality"),
              ("創造性（任意）", "creativity"))
    scores = {}
    for column, (label, field) in zip(st.columns(5), fields):
        with column:
            # Native number inputs commit on blur (including Tab). Deferring
            # reruns keeps focus stable; Register collects every pending value.
            key = f"registration_big5_{field}"
            # Seed once, but keep the widget nullable for the existing None
            # (unanswered) save contract. Never replace a user's cleared value.
            st.session_state.setdefault(key, 50)
            scores[field] = st.number_input(
                label, min_value=0, max_value=100, value=None, step=1, format="%d",
                key=key, on_change="ignore",
            )

    speech_style_id = render_speech_style_cards("registration_speech_style", registration=True)
    user_profile = {
        "speech_style_id": speech_style_id,
        **basic,
        "gender": gender,
        "occupation": occupation,
        "prefecture": prefecture,
        "interests": interests,
        "big5": scores,
    }

    return user_profile


def show_user_edit_form(current_user):
    inject_custom_css()

    st.subheader("プロフィール設定")

    basic = render_basic_profile(current_user, editing=True)

    with st.expander("その他の基本情報（任意）", expanded=False):
        gender_options = ["未選択", "男性", "女性", "その他"]

        current_gender = current_user.get("gender")

        gender = st.selectbox(
            "性別",
            gender_options,
            index=gender_options.index(current_gender)
            if current_gender in gender_options else 0,
            key="edit_gender",
        )

        occupation_options = [
            "未選択",
            "製造業",
            "建設業",
            "情報通信（IT・通信・マスコミ）",
            "卸売・小売・流通",
            "金融・保険・不動産",
            "医療・福祉",
            "飲食・宿泊・サービス",
            "教育・公務・団体",
            "学生",
            "専業主婦・主夫",
            "無職・求職中",
            "その他",
            None,
        ]

        current_occupation = current_user.get("occupation")

        # 選択肢にない職業は「その他」
        if current_occupation in occupation_options:
            occupation_index = occupation_options.index(current_occupation)
        else:
            occupation_index = occupation_options.index("その他")

        occupation_choice = st.selectbox(
            "職業",
            occupation_options,
            index=occupation_index,
            format_func=lambda x: "回答しない" if x is None else x,
            key="edit_occupation_choice",
        )

        if occupation_choice == "その他":
            occupation = st.text_input(
                "職業を入力してください",
                value=(
                    current_occupation
                    if current_occupation not in occupation_options
                    else ""
                ),
                key="edit_occupation_text",
            )
        else:
            occupation = occupation_choice

        prefectures = [
            "未選択",
            "北海道", "青森県", "岩手県", "宮城県", "秋田県",
            "山形県", "福島県", "茨城県", "栃木県", "群馬県",
            "埼玉県", "千葉県", "東京都", "神奈川県", "新潟県",
            "富山県", "石川県", "福井県", "山梨県", "長野県",
            "岐阜県", "静岡県", "愛知県", "三重県", "滋賀県",
            "京都府", "大阪府", "兵庫県", "奈良県", "和歌山県",
            "鳥取県", "島根県", "岡山県", "広島県", "山口県",
            "徳島県", "香川県", "愛媛県", "高知県", "福岡県",
            "佐賀県", "長崎県", "熊本県", "大分県", "宮崎県",
            "鹿児島県", "沖縄県", "海外", "回答しない",
        ]

        current_prefecture = current_user.get("prefecture")

        prefecture = st.selectbox(
            "居住地",
            prefectures,
            index=prefectures.index(current_prefecture)
            if current_prefecture in prefectures else 0,
            key="edit_prefecture",
        )

        interest_options = [
            "国内",
            "国際",
            "経済",
            "エンタメ",
            "スポーツ",
            "IT・テクノロジー",
            "科学",
            "ライフ",
            "地域",
            "その他",
        ]

        interests = st.multiselect(
            "興味のある分野",
            interest_options,
            default=current_user.get("interests", []),
            key="edit_interests",
        )

    st.subheader("Big Five")
    st.caption("BIG5-BASICのT得点を入力してください。")

    big5 = current_user.get("big5", {})
    big5_options = list(range(0, 101)) + [None]

    def big5_input(label, field):
        current_value = big5.get(field)

        index = (
            big5_options.index(current_value)
            if current_value in big5_options
            else 0
        )

        return st.selectbox(
            label,
            big5_options,
            index=index,
            format_func=lambda x: "回答しない" if x is None else str(x),
            key=f"edit_{field}",
        )

    col1, col2, col3, col4, col5 = st.columns(5)

    with col1:
        extraversion = big5_input("外向性", "extraversion")

    with col2:
        agreeableness = big5_input("協調性", "agreeableness")

    with col3:
        conscientiousness = big5_input("勤勉性", "conscientiousness")

    with col4:
        emotionality = big5_input("情動性", "emotionality")

    with col5:
        creativity = big5_input("創造性", "creativity")

    speech_style_id = render_speech_style_cards(
        f"profile_speech_style_{st.session_state.get('user_id', '')}", current_user.get("speech_style_id", "neutral"))
    return {
        "speech_style_id": speech_style_id,
        **basic,
        "gender": gender,
        "occupation": occupation,
        "prefecture": prefecture,
        "interests": interests,
        "big5": {
            "extraversion": extraversion,
            "agreeableness": agreeableness,
            "conscientiousness": conscientiousness,
            "emotionality": emotionality,
            "creativity": creativity,
        },
    }
