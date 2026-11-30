"""App presets inspired by Murai (2019), not personality or speaker types.

Reference: https://jaslli.org/files/proceedings/58_paclic33_postconf.pdf
Profiles are versioned so explicit presets can later seed a learned profile.
No automatic learning is implemented here.
"""
PRESETS = {
    "neutral": ("標準的", "それは少し違うと思う。こっちの方がいいんじゃないかな。", "自然な標準語の常体を使う。"),
    "polite": ("丁寧", "それは少し違うと思います。こちらの方がよいのではないでしょうか。", "です・ます調の自然な敬体を使う。"),
    "frank": ("フランク", "いや、それちょっと違うと思うな。こっちの方がよくない？", "親しみのある口語・常体を使う。"),
    "crude": ("荒っぽい", "いや、それは違うだろ。こっちの方がいいんじゃねえの？", "少し荒い常体の語尾を使う。不必要な暴言、侮辱、人格攻撃は加えない。"),
    "dialect": ("関西弁", "いや、それはちょっと違うんちゃう？こっちの方がええと思うわ。", "自然な関西弁の語尾や言い回しを控えめに使う。方言を多用・誇張しない。"),
    "feminine": ("柔らかい語尾", "それは少し違うと思うの。こっちの方がいいんじゃないかしら。", "の・かしら等の柔らかい語尾を控えめに使う。性別を推定せず、役割語を誇張しない。"),
}


def preset_id(value):
    if isinstance(value, dict):
        value = value.get("preset_id")
    return value if isinstance(value, str) and value in PRESETS else "neutral"


def initial_profile(value="neutral"):
    return {"version": 1, "preset_id": preset_id(value)}


def speech_style_prompt(value, overrides=""):
    name, _, instruction = PRESETS[preset_id(value)]
    return (f"【話し方の初期設定：{name}】\n{instruction}\n"
            "変更するのは語尾、敬体・常体、助詞、言い回しだけ。\n"
            "元の主張、判断、価値観、事実、否定、留保条件、確信の程度と情報量をすべて保持する。\n"
            "話し方から性格・性別・価値観を推定しない。説明・意見・具体例を追加、削除しない。\n"
            "本人の明示的な話し方訂正がある場合は、初期設定より訂正を優先する。\n"
            + (f"【本人の話し方訂正】\n{overrides}\n" if overrides else ""))


def apply_speech_style(text, value=None, overrides=""):
    """Expression-only pass after semantic generation/analysis, never prediction."""
    # Old internal callers without a setting retain their original behavior.
    # The app always passes an explicit persisted ID, including neutral.
    if value is None:
        return text
    from llm import call_llm
    prompt = ("次の文章の意味と情報量を変えず、話し方だけを整えてください。\n"
              + speech_style_prompt(value, overrides) + "\n【元の文章】\n" + text
              + "\n調整後の文章だけを返す。見出しや前置きは不要。")
    result = call_llm(prompt, json_mode=False, temperature=0.1, max_completion_tokens=1200)
    if not isinstance(result, str) or not result.strip():
        raise RuntimeError("話し方の調整に失敗しました。もう一度お試しください。")
    return result.strip()


def render_speech_style_cards(key, current="neutral"):
    import streamlit as st
    st.subheader("あなたの普段の話し方に近いものを選んでください")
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
