from participant_ui import is_user_mode
"""共通価値観だけを別途本人確認する共通UI。"""
from performance_metrics import timed, user_action, mark_action_failed
import streamlit as st
from value_models import RATINGS, rating_code
from value_learning import schema_enabled, generate_common_candidates, confirm_common_value
from value_store import ValueStore
from correction_jobs import deferred_enabled, CorrectionJobs


# 訂正完了後の候補抽出と独立した本人確認画面を表示する関数
@timed('ui.common_values_render')
# 処理内容を変更せず所要時間を計測する関数
def render_common_value_review(user_id, completed_key=None):
    if not schema_enabled():
        return
    if is_user_mode():
        # Keep automatic extraction even while the management interface is hidden.
        marker = f"common_extracted_{user_id}_{completed_key}"
        if completed_key and not st.session_state.get(marker):
            if deferred_enabled():
                st.session_state[marker] = True
            else:
                try:
                    generate_common_candidates(user_id)
                    st.session_state[marker] = True
                except Exception:
                    pass  # Leave retry available on the next run or in developer mode.
        return
    from access_control import require_admin
    require_admin()
    for key in list(st.session_state):
        if key.startswith("common_value_input_"):
            st.session_state[key] = st.session_state[key]
    with st.expander("共通価値観の確認・検索データの同期", expanded=bool(completed_key)):
        try:
            store = ValueStore()
        except Exception as exc:
            st.error(f'価値観原本に接続できません: 詳細は管理者にお問い合わせください。')
            return
        marker = f"common_extracted_{user_id}_{completed_key}"
        extract = st.button("共通価値観候補を更新する", key=f"common_extract_{user_id}")
        if deferred_enabled() and (extract or completed_key):
            if extract:
                import uuid
                try:
                    CorrectionJobs(store.spreadsheet).enqueue(user_id, 'common_extract', 'manual:' + uuid.uuid4().hex)
                    st.info("共通価値観候補の更新を受け付けました。")
                except Exception:
                    st.error("共通価値観候補の更新予定を保存できませんでした。再試行してください。")
            st.session_state[marker] = True
            extract = False
        if extract or (completed_key and not st.session_state.get(marker)):
            with user_action('values.common.extract'):
                try:
                    with st.spinner("複数の訂正から共通する判断基準を確認しています..."):
                        candidates = generate_common_candidates(user_id, store=store)
                    st.session_state[marker] = True
                    st.info(f"共通価値観候補を{len(candidates)}件作成しました。根拠不足・共通性なしの場合は作成しません。")
                except Exception as exc:
                    mark_action_failed()
                    st.error(f'訂正の保存は完了していますが、共通候補の抽出に失敗しました: 詳細は管理者にお問い合わせください。')
                    st.session_state[marker] = True
                    st.caption("「共通価値観候補を更新する」で再試行できます。")
        try:
            rows = store.rows("common_values", user_id)
        except Exception as exc:
            st.error(f'共通価値観を取得できません: 詳細は管理者にお問い合わせください。')
            return
        st.caption("個別価値観への評価とは別の確認です。未確認・否定・判断できない候補は発言生成に使いません。")
        for row in rows:
            cid = row["common_value_id"]
            key = f"common_value_input_{user_id}_{cid}"
            with st.container(border=True):
                st.write("**AIが推定した共通価値観候補**")
                st.write(row["ai_value_text"])
                st.caption(f"確認状態: {row['confirmation_status']} / 異なる訂正の根拠数: {row['evidence_count']}")
                st.write("適用範囲・根拠", row["contexts"])
                rating = st.radio("この共通価値観は当てはまりますか？", RATINGS, index=None, key=key+"_rating")
                correction = ""
                if rating_code(rating) in ("modified", "rejected"):
                    correction = st.text_area("共通価値観の訂正・補足", key=key+"_correction")
                if st.button("この共通価値観の評価を保存する", key=key+"_save"):
                    with user_action('values.common.confirm'):
                        try:
                            confirm_common_value(user_id, cid, rating, correction, store=store)
                            # 開始済み対話のキャッシュは、その対話が終了するまで維持する。
                            st.success("共通価値観の評価を保存しました。次の対話開始から反映されます。")
                        except Exception as exc:
                            mark_action_failed()
                            st.error(f'共通価値観の評価を保存できません: 詳細は管理者にお問い合わせください。')
        if st.button("検索データの同期を再試行する", key=f"common_sync_{user_id}"):
            with user_action('rag.retry_sync'):
                try:
                    if deferred_enabled():
                        import uuid
                        CorrectionJobs(store.spreadsheet).enqueue(user_id, 'rag_sync', 'manual:' + uuid.uuid4().hex)
                        st.info("検索データの同期を受け付けました。")
                    else:
                        st.write(store.sync(user_id))
                except Exception as exc:
                    mark_action_failed()
                    st.error(f'同期を再試行できません: 詳細は管理者にお問い合わせください。')


# 原本保存と検索反映の完了を区別して本人の後続処理状態だけを表示する関数
def render_deferred_status(user_id):
    if not deferred_enabled():
        return
    jobs = CorrectionJobs()
    try:
        state = jobs.status(user_id)
        if not state:
            return
        if state.get('dead') or state.get('retry'):
            st.warning("訂正の原本は保存済みです。検索・価値観候補の更新に未完了の処理があります。")
            if st.button("保存済みデータの後続処理を再試行する", key='deferred_jobs_retry'):
                jobs.retry(user_id)
                st.rerun()
        else:
            st.info("訂正の原本は保存済みです。検索・価値観候補への反映は処理待ちまたは処理中です。未同期の情報は検索に出ない場合があります。")
    except Exception:
        st.warning("後続処理の状態を確認できません。原本の保存結果とは別の状態です。")
