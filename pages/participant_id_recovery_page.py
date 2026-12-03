import streamlit as st
from participant_id_recovery import RecoveryResult, recover_participant_id

NOT_FOUND = '入力された情報に一致する登録情報を確認できませんでした。入力内容をご確認ください。'
CONTACT = '確認できない場合や年齢を登録していない場合は、研究管理者へお問い合わせください。'


def show_participant_id_recovery_page():
    st.subheader('参加者IDの確認')
    st.write('登録時に入力した氏名・表示名と年齢を入力してください。')
    st.caption('氏名・年齢での照合は強い本人確認ではありません。')
    result = st.session_state.get('participant_id_recovery_result')
    if result and result.status == 'matched':
        st.success('登録情報が確認できました。')
        st.markdown(f'## あなたの参加者IDは **{result.user_id}** です。')
    else:
        with st.form('participant_id_recovery_form', enter_to_submit=True, border=False):
            name = st.text_input('氏名・表示名',max_chars=80,key='id_recovery_name',autocomplete='off')
            age = st.number_input('年齢',min_value=0,max_value=130,value=None,step=1,
                                  key='id_recovery_age',placeholder='年齢を入力')
            submitted = st.form_submit_button('参加者IDを確認する',type='primary')
        if submitted:
            result = recover_participant_id(name,age) if name.strip() and age is not None else RecoveryResult('invalid')
            # Clear form PII after each submitted attempt; only the outcome lives
            # in this session and is discarded when returning to login.
            st.session_state.pop('id_recovery_name',None)
            st.session_state.pop('id_recovery_age',None)
            st.session_state.participant_id_recovery_result = result
            st.rerun()
        if result:
            if result.status == 'invalid':
                st.warning('氏名・表示名と年齢を入力してください。')
            elif result.status == 'unavailable':
                st.warning('現在、参加者IDの確認を利用できません。研究管理者へお問い合わせください。')
            else:
                st.warning(NOT_FOUND)
        st.caption(CONTACT)
    if st.button('ログイン画面に戻る'):
        for key in ('participant_id_recovery_mode','participant_id_recovery_result',
                    'id_recovery_name','id_recovery_age'):
            st.session_state.pop(key,None)
        st.rerun()
