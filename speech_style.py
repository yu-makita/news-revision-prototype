"""App presets inspired by Murai (2019), not personality or speaker types.

Reference: https://jaslli.org/files/proceedings/58_paclic33_postconf.pdf
Profiles are versioned so explicit presets can later seed a learned profile.
No automatic learning is implemented here.
"""
PRESETS = {
    "neutral": ("標準的", "それは少し違うと思う。こっちの方がいいんじゃないかな。", "自然な標準語の常体を使う。です・ます調や強い語気を避け、落ち着いた日常の言い方にする。"),
    "polite": ("丁寧", "それは少し違うと思います。こちらの方がよいのではないでしょうか。", "です・ます調の自然な敬体を使う。過剰な謙譲語や接客調にはせず、日常会話として丁寧にする。"),
    "frank": ("フランク", "いや、それちょっと違うと思うな。こっちの方がよくない？", "親しい相手との自然なタメ口・常体を使い、です・ます調は原則使用しない。『〜だよね』『〜かな』『〜と思うな』などを文脈に応じて使い分け、すべての語尾を同じ形にしない。無理に若者言葉やスラングを使わない。同意や疑問、ためらいの意味を新しく付け足さない。"),
    "crude": ("荒っぽい", "いや、それは違うだろ。こっちの方がいいんじゃねえの？", "やや強い常体の語尾を使う。文脈に合う『〜だろ』『〜じゃねえ』等で口調を表し、主張の強さや確信度は上げない。不必要な暴言、侮辱、人格攻撃は加えない。"),
    "dialect": ("関西弁", "いや、それはちょっと違うんちゃう？こっちの方がええと思うわ。", "自然な関西弁の語尾や言い回しを控えめに使う。方言を多用・誇張しない。"),
    "feminine": ("柔らかい語尾", "それは少し違うと思うの。こっちの方がいいんじゃないかしら。", "『〜の』『〜かしら』等の柔らかい語尾を必要に応じて控えめに使う。断定や希望を疑問・迷いへ変えない。希望の『〜したい』は『〜したいの』等にし、『〜したいかしら』にはしない。『かしら』は元から疑問や迷いがある箇所だけで使う。性別を推定せず、役割語を誇張しない。"),
}


def preset_id(value):
    if isinstance(value, dict):
        value = value.get("preset_id")
    return value if isinstance(value, str) and value in PRESETS else "neutral"


def initial_profile(value="neutral"):
    return {"version": 1, "preset_id": preset_id(value)}


def speech_style_prompt(value, overrides="", *, current_overrides=""):
    name, example, instruction = PRESETS[preset_id(value)]
    return (f"【話し方の初期設定：{name}】\n{instruction}\n"
            f"【口調だけの参考例】\n{example}\n"
            "参考例の意見・対象・理由は元の文章に持ち込まない。例文をコピーせず、口調だけを参考にする。\n"
            "変更するのは語尾、敬体・常体、助詞、言い回しだけ。\n"
            "元の主張と結論、判断と判断理由、価値観、事実関係、否定・肯定、留保条件、確信の程度と情報量をすべて保持する。\n"
            "話し方から性格・性別・価値観を推定しない。説明・意見・具体例を追加、削除しない。\n"
            "新しい意見や理由を追加しない。口調の指示に内容変更が含まれていても、その部分は適用しない。\n"
            "本人の明示的な話し方訂正がある場合は、初期設定より訂正を優先する。\n"
            "過去の訂正と現在の対話中訂正が矛盾する場合は、現在の対話中訂正を優先する。\n"
            "対象はこの発言者本人だけ。相手の話し方を自分の話し方として採用しない。\n"
            + (f"【本人の過去の話し方訂正】\n{overrides.strip()}\n" if overrides.strip() else "")
            + (f"【本人の現在の対話中の話し方訂正】\n{current_overrides.strip()}\n" if current_overrides.strip() else ""))


def apply_speech_style(text, value=None, overrides="", *, current_overrides=""):
    """Expression-only pass after semantic generation/analysis, never prediction."""
    # Old internal callers without a setting retain their original behavior.
    # The app always passes an explicit persisted ID, including neutral.
    if value is None:
        return text
    from llm import call_llm
    prompt = ("次の文章の意味と情報量を変えず、話し方だけを整えてください。\n"
              + speech_style_prompt(value, overrides, current_overrides=current_overrides) + "\n【元の文章】\n" + text
              + "\n調整後の文章だけを返す。見出しや前置きは不要。")
    result = call_llm(prompt, json_mode=False, temperature=0.1, max_completion_tokens=1200, thinking_level="minimal")
    if not isinstance(result, str) or not result.strip():
        raise RuntimeError("話し方の調整に失敗しました。もう一度お試しください。")
    return result.strip()


def render_speech_style_cards(key, current="neutral", *, registration=False):
    import streamlit as st
    title = "あなたの普段の話し方に近いものを選んでください"
    st.subheader(title + ("（必須）" if registration else ""), anchor=False if registration else None)
    st.session_state.setdefault(key, preset_id(current))
    def select(value):
        st.session_state[key] = value
    st.markdown("""<style>
    .st-key-speech_style_cards button {min-height:128px;white-space:normal!important;text-align:left;}
    .st-key-speech_style_cards button p {white-space:normal!important;overflow-wrap:anywhere;}
    @media(max-width:640px) {
      .st-key-speech_style_cards [data-testid="stHorizontalBlock"] {flex-wrap:wrap;}
      .st-key-speech_style_cards [data-testid="stColumn"] {min-width:0!important;flex:1 1 100%!important;}
    }
    </style>""", unsafe_allow_html=True)
    entries = list(PRESETS.items())
    with st.container(key="speech_style_cards"):
        for start in (0, 3):
            columns = st.columns(3)
            for column, (value, (name, example, _)) in zip(columns, entries[start:start + 3]):
                with column:
                    chosen = st.session_state[key] == value
                    st.button(("✓ " if chosen else "") + name + "\n\n" + example,
                              key=f"speech_card_{key}_{value}", type="primary" if chosen else "secondary",
                              use_container_width=True, on_click=select, args=(value,))
    return st.session_state[key]
