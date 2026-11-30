"""本人による種類選択と保存済み訂正の追記編集UI。"""
from performance_metrics import timed, user_action, mark_action_failed
import streamlit as st
from correction_types import CORRECTION_TYPES, TYPE_HELP, effective_corrections, revise_correction
from value_learning import schema_enabled
from value_store import ValueStore


# 最初の選択と確定する種類を区別する選択欄を表示する関数
def render_type_selector(prefix, default=None, selected_type=None, disabled=False, input_default=None):
    if not schema_enabled():
        st.caption("種類を含む保存には、シート準備とVALUE_SCHEMA_V2_ENABLEDの有効化が必要です。")
    options = list(CORRECTION_TYPES)
    kind = st.radio("何を訂正しますか？", options=options,
        format_func=lambda code: CORRECTION_TYPES[code] + "：" + TYPE_HELP[code],
        index=options.index(default) if default in options else None, key=prefix+"_type", disabled=disabled)
    initial_key = prefix + "_initial"
    if initial_key not in st.session_state and (selected_type or kind):
        st.session_state[initial_key] = selected_type or kind
    form = st.radio("入力する文章の形式", options=["replacement", "instruction"],
        format_func=lambda code: "訂正後の発言全文" if code == "replacement" else "分身AIへの修正指示（発言文ではない）",
        index=(["replacement", "instruction"].index(input_default) if kind == default and input_default in ("replacement", "instruction")
               else 1 if kind == "style" else 0), key=prefix+"_form_"+str(kind), disabled=disabled or kind is None)
    return {"selected_type": st.session_state.get(initial_key) or "unknown", "final_type": kind or "unknown", "input_kind": form}


# 過去の原本を保持したまま種類と内容を再編集する画面を表示する関数
@timed('ui.correction_editor_render')
# 処理内容を変更せず所要時間を計測する関数
def render_correction_editor(user_id):
    from access_control import require_admin, require_owner
    require_admin()
    require_owner(user_id, write=True)
    if not schema_enabled():
        return
    with st.expander("保存済み訂正の種類・内容を編集する"):
        try:
            store = ValueStore()
            current = effective_corrections(store, user_id)
        except Exception as exc:
            st.error(f'訂正原本を取得できません: 詳細は管理者にお問い合わせください。')
            return
        if not current:
            st.caption("保存済みの訂正はありません。")
            return
        pending = st.session_state.get("correction_editor_pending")
        if pending and pending["user_id"] != user_id:
            st.warning("別ユーザーの編集内容を保持しています。元のユーザーで再試行してください。")
            return
        cid = st.selectbox("編集する訂正", options=list(current), disabled=bool(pending),
            format_func=lambda key: f"{current[key].get('context_title', '')} / {key} / {current[key]['final_type']}")
        if pending:
            cid = pending["correction_id"]
        root = current[cid]
        prefix = f"saved_correction_{user_id}_{root['revision_id']}"
        st.write("元のAI発言", root["original_ai_text"])
        related = [r for r in store.rows("individual_values", user_id) if r.get("correction_id") == cid]
        if related:
            with st.expander("以前の個別価値観の原本（現在有効とは限りません）"):
                st.write([{k: r.get(k, "") for k in ("individual_value_id", "value_text", "user_correction", "confirmation_status")} for r in related])
            st.caption("分類の変更はこの訂正単位で行い、関連する旧価値観は削除せず利用を停止します。")
        st.caption(f"最初の選択: {root['selected_type']} / 現在の種類: {root['final_type']}")
        selection = render_type_selector(prefix, default=root["final_type"], selected_type=root["selected_type"], disabled=bool(pending), input_default=root["input_kind"])
        text = st.text_area("訂正内容・原文", value=root["user_corrected_text"], key=prefix+"_text", disabled=bool(pending))
        confirmed = False
        if selection["final_type"] == "value":
            confirmed = st.checkbox("この訂正原文を、私の価値観・判断基準として確認する", key=prefix+"_confirm", disabled=bool(pending))
        st.caption("元の記録と履歴は残します。種類や文章を変更すると、旧版から得た価値観は利用を停止します。")
        if pending and st.button("保存済みの現在版を再読込して編集する", key="correction_editor_reload"):
            st.session_state.pop("correction_editor_pending", None)
            st.rerun()
        if st.button("履歴を残して保存する" if not pending else "検索同期を再試行する", key=prefix+"_save"):
            with user_action('correction.edit_save'):
                if not pending and (selection["final_type"] == "unknown" or not text.strip()):
                    st.warning("訂正種類と内容を入力してください。")
                    return
                payload = pending or dict(user_id=user_id, correction_id=cid,
                    final_type=selection["final_type"], corrected_text=text,
                    expected_revision_id=root["revision_id"], input_form=selection["input_kind"], confirmed_value=confirmed)
                try:
                    result = revise_correction(**payload, store=store)
                    st.session_state.dlg_persona_refresh_user = user_id
                    if result["sync"]["failed"]:
                        st.session_state.correction_editor_pending = payload
                        mark_action_failed()
                        st.error("編集履歴は保存済みです。旧版の利用は停止しています。検索同期を再試行してください。")
                    else:
                        st.session_state.pop("correction_editor_pending", None)
                        st.success("変更履歴と現在版を保存しました。旧版は検索・学習から除外します。")
                    if result["sync"].get("deferred"):
                        st.info("検索データへの反映はバックグラウンドで処理します。")
                except Exception as exc:
                    mark_action_failed()
                    st.session_state.dlg_persona_refresh_user = user_id
                    mark_action_failed()
                    st.error(f'編集・同期に失敗しました。履歴が保存済みの場合もあるため、同じ内容で再試行してください: 詳細は管理者にお問い合わせください。')
                    st.session_state.correction_editor_pending = payload
