"""Shared native Streamlit controls for bounded, server-filtered tables."""
import hashlib
import json
import streamlit as st


def toolbar(prefix, *, kinds=None, user_id=None, allow_user=True, start=None, end=None):
    columns = st.columns([6,2,1])
    keyword = columns[0].text_input('キーワード検索', placeholder='名前・記録種類・タイトルなどを検索',
                                    label_visibility='collapsed', key=prefix+'_keyword', max_chars=200)
    selected_kinds = []
    with columns[-2].popover('絞り込み',key=prefix+'_filters'):
        if kinds is not None:
            kind = st.selectbox('記録種類',['すべて',*kinds],key=prefix+'_kind')
            selected_kinds = [] if kind == 'すべて' else [kind]
        if allow_user and user_id is None:
            user_id = st.text_input('参加者ID（空欄は全員）', key=prefix+'_user').strip().upper() or None
        elif user_id:
            st.caption('参加者ID：'+user_id)
        first = st.date_input('開始日（JST）', value=start, key=prefix+'_start')
        last = st.date_input('終了日（JST）', value=end, key=prefix+'_end')
    download = columns[-1].empty()
    filters = dict(user_id=user_id, keyword=keyword, start=first, end=last)
    if kinds is not None:
        filters['kinds'] = selected_kinds
    return filters, download


def page_state(prefix, filters):
    size = st.session_state.get(prefix+'_size',25)
    fingerprint = hashlib.sha256(json.dumps([filters,size],sort_keys=True,default=str).encode()).hexdigest()
    if st.session_state.get(prefix+'_filter_signature') != fingerprint:
        st.session_state[prefix+'_page'] = 1
        st.session_state[prefix+'_filter_signature'] = fingerprint
    return int(st.session_state.get(prefix+'_page',1)), size


def footer(prefix, result, size):
    page, pages, total = result['page'], result['pages'], result['total']
    st.session_state[prefix+'_page'] = page
    columns = st.columns([3, 2, 1, 1, 2, 1, 1])
    first = (page-1)*size+1 if total else 0
    last = min(page*size,total)
    columns[0].caption(f'{first}–{last} / 全{total}件')
    def go(target):
        st.session_state[prefix+'_page'] = target
    columns[1].selectbox('表示件数', [25,50,100], format_func=lambda n:f'{n}件ずつ表示',
                         label_visibility='collapsed',key=prefix+'_size',on_change=go,args=(1,))
    columns[2].button('«',help='最初のページへ',key=prefix+'_first',disabled=page<=1,on_click=go,args=(1,))
    columns[3].button('‹',help='前のページへ',key=prefix+'_previous',disabled=page<=1,on_click=go,args=(page-1,))
    columns[4].caption(f'{page} / {pages} ページ')
    columns[5].button('›',help='次のページへ',key=prefix+'_next',disabled=page>=pages,on_click=go,args=(page+1,))
    columns[6].button('»',help='最後のページへ',key=prefix+'_last',disabled=page>=pages,on_click=go,args=(pages,))
