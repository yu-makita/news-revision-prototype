"""Participant-facing components; persistence continues through the existing routes."""
import streamlit as st

from news_feedback import REASON_CATEGORIES


# is_user_modeの処理を実行する関数
def is_user_mode():
    from access_control import is_admin, in_web_session
    if in_web_session() and not is_admin():
        return True
    return st.session_state.get("ui_mode", "ユーザー") == "ユーザー"


# preserve_mode_inputsの処理を実行する関数
def preserve_mode_inputs():
    # Detach widget state from widget lifetime, including hidden management inputs.
    for key in list(st.session_state):
        if key.startswith(("review_", "tendency_", "participant_edit_", "participant_reason_", "participant_news_preview", "opinion_", "user_custom_value_", "common_value_input_", "saved_correction_")):
            st.session_state[key] = st.session_state[key]


# render_mode_switchの処理を実行する関数
def render_mode_switch():
    preserve_mode_inputs()
    from access_control import is_admin
    if is_admin():
        st.sidebar.radio("表示モード", ("ユーザー", "開発者"), key="ui_mode", horizontal=True)
    else:
        st.session_state.ui_mode = "ユーザー"
    st.markdown("""<style>
    [data-testid="stSidebarNav"] {display:none;}
    @media(max-width:640px) {
      .block-container {padding-left:1rem!important;padding-right:1rem!important;}
      [data-testid="stHorizontalBlock"] {flex-wrap:wrap;}
      [data-testid="stColumn"] {min-width: min(100%, 280px)!important;flex:1 1 280px!important;}
    }
    </style>""", unsafe_allow_html=True)


# render_news_listの処理を実行する関数
def render_news_list(news_items, recommended, select, key_prefix=""):
    st.subheader("気になるニュースを選んでください")
    recommended_id = (recommended or {}).get("news_id")
    preview_key = key_prefix + "participant_news_preview"
    # previewの処理を実行する関数
    def preview(news_id):
        st.session_state[preview_key] = news_id

    st.markdown("""<style>
    .st-key-participant_news_grid button {height:128px!important; padding:12px 16px!important;
      border-radius:14px!important; text-align:left!important; justify-content:flex-start!important;
      box-shadow:none!important; overflow:hidden; align-items:flex-start!important;}
    .st-key-participant_news_grid button [data-testid="stMarkdownContainer"] {width:100%;min-width:0;}
    .st-key-participant_news_grid button p {font-size:14px!important;line-height:1.5!important;
      white-space:normal!important;text-overflow:clip!important;overflow-wrap:anywhere!important;}
    .st-key-participant_news_grid button p:first-child {font-size:12px!important;margin-bottom:6px!important;}
    .st-key-participant_news_grid button p:last-child {display:-webkit-box!important;
      -webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden!important;margin-bottom:0!important;}
    .st-key-participant_news_grid button[kind="primary"] {background:#4F46E5!important;
      border:2px solid #4F46E5!important;}
    .st-key-participant_news_grid button[kind="primary"] * {color:#FFFFFF!important;}
    .st-key-participant_news_grid .st-key-participant_ai_recommendation div.stButton > button {
      background-color:#FDE68A!important;background-image:none!important;
      border:2px solid #D97706!important;box-shadow:none!important;}
    .st-key-participant_news_grid .st-key-participant_ai_recommendation div.stButton > button,
    .st-key-participant_news_grid .st-key-participant_ai_recommendation div.stButton > button * {color:#713F12!important;}
    .st-key-participant_news_grid .st-key-participant_ai_recommendation div.stButton > button:hover {
      background-color:#FCD34D!important;border-color:#B45309!important;}
    .st-key-participant_news_grid .st-key-participant_ai_recommendation div.stButton > button[kind="primary"] {
      border:3px solid #92400E!important;box-shadow:inset 0 0 0 1px #92400E!important;}
    .st-key-participant_ai_recommendation button p:first-child {font-weight:800!important;}
    .st-key-participant_news_grid [data-testid="stHorizontalBlock"] {gap:12px!important;}
    @media(max-width:640px) {
      .st-key-participant_news_grid [data-testid="stColumn"] {min-width:0!important;flex:1 1 100%!important;}
      .st-key-participant_news_grid button {height:128px!important;min-height:128px!important;}
    }
    </style>""", unsafe_allow_html=True)
    with st.container(key="participant_news_grid"):
        for start in range(0, len(news_items), 3):
            columns = st.columns(3)
            for index in range(start, min(start + 3, len(news_items))):
                news = news_items[index]
                selected = st.session_state.get(preview_key) == news["news_id"]
                category = str(news.get("category") or "ニュース")
                is_recommended = bool(recommended_id and news['news_id'] == recommended_id)
                label = ("✓ " if selected else "") + ("✨ AIのおすすめ · " if is_recommended else "") + category
                with columns[index - start], st.container(key="participant_ai_recommendation" if is_recommended else f"participant_news_card_{index}"):
                    st.button(label + "\n\n" + str(news.get("title", "タイトルなし")),
                              key=f"{key_prefix}participant_news_{news['news_id']}_{index}",
                              type="primary" if selected else "secondary", use_container_width=True,
                              on_click=preview, args=(news["news_id"],))
    news = next((n for n in news_items if n["news_id"] == st.session_state.get(preview_key)), None)
    if news:
        with st.container(border=True):
            st.caption("選択中の記事")
            from html import escape
            from urllib.parse import urlsplit
            title = str(news.get("title", ""))
            url = str(news.get("url") or "")
            if urlsplit(url).scheme.lower() in ("http", "https"):
                st.markdown(f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer" style="font-weight:700;overflow-wrap:anywhere;">{escape(title)}</a>', unsafe_allow_html=True)
            else:
                st.write("**" + title + "**")
            st.write(news.get("ai_summary") or news.get("summary") or "概要がありません。")
            if st.button("この記事で進む", key=key_prefix+"participant_news_confirm", type="primary", use_container_width=True):
                select(news["news_id"], news_items, recommended)
    if st.button("読みたいニュースがない", use_container_width=True, **({"key":key_prefix+"none"} if key_prefix else {})):
        select("__NONE__", news_items, recommended)


# render_opinion_editorの処理を実行する関数
def render_opinion_editor(news_id, original, disabled):
    key = f"review_user_opinion_{news_id}"
    st.session_state.setdefault(key, original)
    with st.container(border=True):
        st.write(st.session_state[key])
        action = st.radio("AIが整理したあなたの意見", ("このままでよい", "修正する"),
                          key=f"participant_edit_{news_id}", horizontal=True, disabled=disabled)
        if action == "修正する":
            st.text_area("あなたの意見を修正", key=key, disabled=disabled)


# render_compact_textの処理を実行する関数
def render_compact_text(text, limit=100):
    """Keep the complete hypothesis available without filling the initial view."""
    text = str(text)
    st.write(text if len(text) <= limit else text[:limit] + "…")
    if len(text) > limit:
        with st.expander("全文を読む"):
            st.write(text)


# render_reason_inputの処理を実行する関数
def render_reason_input(news_id, disabled):
    st.radio("AIの予測とあなたの意見が違った理由は？", REASON_CATEGORIES,
             index=None, key=f"participant_reason_category_{news_id}", disabled=disabled)
    st.text_area("補足（任意）", key=f"participant_reason_text_{news_id}",
                 height=80, disabled=disabled, placeholder="必要なら、短く教えてください。")


# render_ratingの処理を実行する関数
def render_rating(key, disabled=False):
    # Keep the existing canonical key/values shared with developer mode and
    # persistence. No initial selection means an unanswered hypothesis stays None.
    return st.radio(
        "この推測はあなたに当てはまりますか？",
        options=["合っている", "一部合っている", "違う", "判断できない"],
        index=None, key=key, disabled=disabled, horizontal=True,
    )


# render_opinion_choicesの処理を実行する関数
def render_opinion_choices(options, key):
    st.caption("気になる意見を開いて全文を読み、1つ選んでください。")
    for option, text in options.items():
        if option == "none":
            continue
        preview = text[:42] + ("…" if len(text) > 42 else "")
        with st.expander(f"意見 {option} · {preview}"):
            st.write(text)
            if st.button("この意見を選ぶ", key=f"participant_{key}_{option}"):
                st.session_state[key] = option
    if st.button("該当する意見がない", key=f"participant_{key}_none"):
        st.session_state[key] = "none"
    selected = st.session_state.get(key)
    if selected in options:
        st.success("**選択中**\n\n" + options[selected])
    return selected


# render_opinion_selectorの処理を実行する関数
def render_opinion_selector(candidates, key, developer=False):
    """One canonical selection, distinct from slider browsing and AI prediction."""
    from opinion_structure import opinion_options, uses_axis
    options = opinion_options(candidates)
    st.subheader("あなたの考えに近い意見は？")
    st.write(candidates.get("main_issue", ""))
    axis = uses_axis(candidates)
    if developer:
        if axis:
            st.caption("主軸 1〜7 · " + candidates["left_label"] + " → " + candidates["right_label"])
            st.caption("別視点 8〜10 · 主軸とは異なる観点")
        else:
            st.caption("独立した10意見（旧形式・フォールバック）")

        # labelの処理を実行する関数
        def label(option):
            if option == "none":
                return "該当する意見がない"
            number = int(option)
            group = "主軸" if axis and number <= 7 else "別視点" if axis else "意見"
            perspective = ""
            if number >= 8:
                perspective = candidates["alternative_perspectives"][number - 8].get("perspective", "")
            return f"{group} {option}" + (f"【{perspective}】" if perspective else "") + " · " + options[option]

        # A separate widget key avoids mixing a radio's lifetime with canonical
        # state written by user-mode buttons. index=None never confirms a draft.
        radio_key = key + "_developer_radio"
        st.session_state[radio_key] = st.session_state.get(key)
        # changedの処理を実行する関数
        def changed():
            st.session_state[key] = st.session_state[radio_key]
        st.radio("自分の考えに最も近い意見", list(options) + ["none"], index=None,
                 format_func=label, key=radio_key, on_change=changed)
        with st.expander("生成内容の詳細", expanded=False):
            st.json(candidates)
        return st.session_state.get(key)
    if not axis:
        # Legacy and independent fallback candidates have no meaningful order.
        selected = render_opinion_choices(options | {"none": "該当する意見がない"}, key)
        return selected

    # chooseの処理を実行する関数
    def choose(option):
        st.session_state[key] = option

    with st.container(key="opinion_axis_labels"):
        left, right = st.columns(2)
        left.caption("1 · " + candidates["left_label"])
        right.caption("7 · " + candidates["right_label"])
    position = st.select_slider("意見の位置", options=list(range(1, 8)), value=4, key=key + "_position")
    st.caption("1　 ·　 2　 ·　 3　 ·　 4　 ·　 5　 ·　 6　 ·　 7")
    with st.container(border=True):
        st.caption(f"この位置の意見 · {position} / 7")
        st.write(options[str(position)])
        st.button("この意見を選ぶ", key=f"participant_{key}_axis", type="primary",
                  on_click=choose, args=(str(position),), use_container_width=True)
    with st.expander("別の視点から選ぶ", expanded=False):
        for number, item in enumerate(candidates["alternative_perspectives"], 8):
            option = str(number)
            selected = st.session_state.get(key) == option
            st.button(("✓ " if selected else "") + f"意見{option} · " + item["perspective"] + "\n\n" + options[option],
                      key=f"participant_{key}_{option}", on_click=choose, args=(option,),
                      type="primary" if selected else "secondary", use_container_width=True)
    st.button("該当する意見がない", key=f"participant_{key}_none", on_click=choose, args=("none",))
    selected = st.session_state.get(key)
    if selected:
        # Do not repeat an old axis text while previewing a different position.
        if selected == "none":
            st.success("✓ 該当する意見がない")
        elif int(selected) > 7:
            st.success(f"✓ 別視点の意見{selected} を選択中")
        else:
            st.success(f"✓ 意見 {selected} を選択中" + ("（位置を変えただけでは選択は変わりません）" if selected != str(position) else ""))
    return selected
