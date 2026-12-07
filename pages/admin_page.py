"""Read-only research console. Only the active tab queries research records."""
import hashlib
import json
import streamlit as st
from access_control import require_admin
from research_data import ResearchReader, display_rows, csv_bytes, JST
from basic_profile import partner_label
from research_data import clean, instant
from research_history import KINDS
from history_presentation import record_details, details_html


def render_current_records(reader, table, label, user_id, *, start=None, end=None, naive_zone='UTC', utc=False):
    from admin_table_controls import toolbar,page_state,footer
    prefix='admin_current_records'
    filters,download=toolbar(prefix,user_id=user_id,start=start,end=end)
    if filters['start'] and filters['end'] and filters['start']>filters['end']:
        st.error('開始日と終了日を確認してください。')
        return
    if (filters['start'] or filters['end']) and reader.timestamp(table,naive_zone) is None:
        st.warning('この保存記録には日時項目がありません。期間の絞り込みを解除してください。')
        return
    page,size=page_state(prefix,dict(filters,table=table,naive_zone=naive_zone))
    result=reader.page(table,**filters,page=page,size=size,naive_zone=naive_zone)
    download.download_button('CSV',csv_bytes(display_rows(result['rows'],naive_zone,utc)),file_name='saved_records.csv',mime='text/csv',key=prefix+'_csv',disabled=not result['rows'])
    signature=hashlib.sha256(str((filters,table,result['page'],size,naive_zone)).encode()).hexdigest()[:16]
    rows = [{'日時（JST）': (instant(r.get('created_at') or r.get('updated_at'),naive_zone).astimezone(JST).strftime('%Y/%m/%d %H:%M:%S')
                             if instant(r.get('created_at') or r.get('updated_at'),naive_zone) else '日時未保存'),
             '記録の種類':label,'保存内容の概要':str(clean(r.get('value_text') or r.get('text_content') or r.get('ai_hypothesis') or
                 ((r.get('metadata') or {}).get('text') if isinstance(r.get('metadata'),dict) else '') or ''))} for r in result['rows']]
    if not rows:
        st.info('該当する保存記録はありません。')
        footer(prefix,result,size)
        return
    row_signature = hashlib.sha256(json.dumps(result['rows'],default=str,sort_keys=True).encode()).hexdigest()[:12]
    selection = st.dataframe(rows,hide_index=True,width='stretch',on_select='rerun',selection_mode='single-row',key='admin_current_table_'+signature+str(result['page'])+row_signature)
    footer(prefix,result,size)
    selected = selection.get('selection',{}).get('rows',[])
    if selected and 0 <= selected[0] < len(result['rows']):
        st.html(details_html(record_details(result['rows'][selected[0]],naive_zone,utc)))


def render_history(reader, prefix, *, user_id=None, start=None, end=None, naive_zone='UTC', utc=False):
    from admin_table_controls import toolbar, page_state, footer
    filters, download = toolbar(prefix,kinds=KINDS,user_id=user_id,start=start,end=end)
    if filters['start'] and filters['end'] and filters['start']>filters['end']:
        st.error('開始日と終了日を確認してください。')
        return
    page, size = page_state(prefix,dict(filters,naive_zone=naive_zone))
    result = reader.history(**filters,naive_zone=naive_zone,size=size,page=page)
    download.download_button('CSV',csv_bytes(display_rows(result['rows'],naive_zone,utc)),file_name='participant_history.csv',
                             mime='text/csv',key=prefix+'_csv',disabled=not result['rows'])
    if not result['rows']:
        st.info('条件に一致する保存済み履歴はありません。')
        footer(prefix,result,size)
        return
    key = prefix + '_' + hashlib.sha256(str((filters,size,result['page'],naive_zone)).encode()).hexdigest()[:16]
    from history_presentation import history_overview, history_details, details_html
    row_signature = hashlib.sha256('|'.join(r['event_key'] for r in result['rows']).encode()).hexdigest()[:16]
    selected = st.dataframe(history_overview(result['rows'], naive_zone), hide_index=True, width='stretch',
        height=min(600, 36 + 35 * len(result['rows'])), row_height=35,
        column_config={'日時（JST）':st.column_config.TextColumn(width=155),
                       'ユーザー名・参加者ID':st.column_config.TextColumn(width=180),
                       '記録の種類':st.column_config.TextColumn(width=180),
                       'ニュースタイトル・対話テーマ・記録の概要':st.column_config.TextColumn(width='large')},
        on_select='rerun', selection_mode='single-row', key=key+f'_table_{size}_{result["page"]}_{row_signature}')
    footer(prefix,result,size)
    st.caption('履歴は複製を除外。氏名は現在のプロフィール。日時はJST・不明分は末尾（未指定日時は選択した解釈）。現在状態は別表示です。')
    indices = selected.get('selection', {}).get('rows', [])
    if indices and 0 <= indices[0] < len(result['rows']):
        st.markdown('#### 選択した記録の詳細')
        st.html(details_html(history_details(result['rows'][indices[0]], naive_zone, utc)))


def list_research_participants():
    require_admin()
    return [(row['user_id'],) for row in ResearchReader().participants()]


def render_export_table(reader,table,*,start=None,end=None,naive_zone='UTC',utc=False):
    from admin_table_controls import toolbar,page_state,footer
    prefix='admin_export'
    filters,download=toolbar(prefix,start=start,end=end,allow_user='user_id' in reader.columns(table))
    if filters['start'] and filters['end'] and filters['start']>filters['end']:
        st.error('開始日と終了日を確認してください。')
        return
    if (filters['start'] or filters['end']) and reader.timestamp(table,naive_zone) is None:
        st.warning('この表には日時項目がありません。期間の絞り込みを解除してください。')
        return
    page,size=page_state(prefix,dict(filters,table=table,naive_zone=naive_zone))
    result=reader.page(table,**filters,page=page,size=size,naive_zone=naive_zone)
    rows=display_rows(result['rows'],naive_zone,utc)
    download.download_button('CSV',csv_bytes(rows),file_name=table.replace('.','_')+'.csv',mime='text/csv',key=prefix+'_csv',disabled=not rows)
    if rows:
        st.dataframe(rows,hide_index=True,width='stretch')
    else:
        st.info('条件に一致する保存済みデータはありません。')
    footer(prefix,result,size)
    if rows:
        with st.expander('ページ内のデータ詳細（JSON）'):
            st.json(clean(result['rows']),expanded=False)


def render_page(reader, table, prefix, *, user_id=None, start=None, end=None, extra=None, naive_zone='UTC', utc=False):
    if table not in reader.catalog():
        st.info(f'{table} はこのDBにありません。')
        return
    if (start or end) and reader.timestamp(table, naive_zone) is None:
        st.warning('このテーブルには日時項目がありません。日時フィルターを解除して確認してください。')
        return
    signature = hashlib.sha256(json.dumps([table, user_id, str(start), str(end), extra, naive_zone], sort_keys=True).encode()).hexdigest()[:16]
    key = prefix + '_' + signature
    a, b = st.columns(2)
    size = a.selectbox('1ページの件数', [25, 50, 100], key=key+'_size')
    page = int(b.number_input('ページ', min_value=1, step=1, value=1, key=key+'_page'))
    result = reader.page(table, user_id=user_id, start=start, end=end, extra=extra, page=page, size=size, naive_zone=naive_zone)
    st.caption(f"{table}｜{result['total']}件｜{result['page']} / {result['pages']}ページ")
    rows = display_rows(result['rows'], naive_zone, utc)
    if not rows:
        st.info('該当する保存済みデータはありません。')
        return
    st.dataframe(rows, hide_index=True, width='stretch')
    st.download_button('このページをCSVで保存', csv_bytes(rows), file_name=table.replace('.', '_')+f"_{result['page']}.csv",
                       mime='text/csv', key=key+'_csv')
    with st.expander('ページ内のデータ詳細（JSON）'):
        from research_data import clean
        st.json(clean(result['rows']), expanded=False)


def show_admin_page():
    require_admin()
    st.markdown('<style>.block-container {max-width:1600px!important;padding:1.5rem 1.5rem 2rem!important;} @media(max-width:640px){.block-container{padding:1rem!important;}}</style>',unsafe_allow_html=True)
    st.subheader('研究データ管理')
    st.caption('読み取り専用｜表示・CSV出力は現在のページ単位です。認証情報・内部エラー詳細は除外します。')
    reader = ResearchReader()
    with st.expander('日時の表示・絞り込み'):
        naive_zone = st.selectbox('タイムゾーン未指定の保存日時の解釈', ['UTC', 'Asia/Tokyo'], key='admin_naive_zone')
        st.caption('未指定の日時は保存元のタイムゾーンを特定できません。Cloudの記録は通常UTC、旧ローカル記録は日本時間の場合があります。保存値も併記します。')
        utc = st.checkbox('UTCも表示', key='admin_show_utc')
        date_filter = st.checkbox('日時で絞り込む（日本時間）', key='admin_date_filter')
        start = end = None
        if date_filter:
            left, right = st.columns(2)
            start = left.date_input('開始日', key='admin_start')
            end = right.date_input('終了日', key='admin_end')
            if start > end:
                st.error('開始日と終了日を確認してください。')
                return
    tabs = st.tabs(['① ダッシュボード', '② 全ユーザーの履歴', '③ ユーザー別記録', '④ 全データ・CSV出力', '⑤ 同期ジョブ'],
                   key='admin_tabs', on_change='rerun')
    for index, tab in enumerate(tabs):
        if not tab.open:
            continue
        with tab:
            try:
                if index == 0:
                    counts, latest = reader.dashboard(naive_zone)
                    columns = st.columns(3)
                    for n, (label, value) in enumerate(counts.items()):
                        columns[n % 3].metric(label, value if value is not None else '未作成')
                    st.write('最終記録日時：' + (latest.astimezone(JST).isoformat(sep=' ', timespec='seconds') if latest else '記録なし'))
                    if latest and utc:
                        st.write('保存日時（UTC）：' + latest.isoformat())
                    st.caption('全期間の保存件数。意見訂正はnews_opinion_recordsの記録数、対話訂正はcorrection_evidenceのsource_type=dialogue。価値観と共通価値観の評価件数は別集計です。')
                elif index == 1:
                    render_history(reader, 'admin_all_history', start=start, end=end, naive_zone=naive_zone, utc=utc)
                elif index == 2:
                    search = st.text_input('氏名・参加者IDで検索', key='admin_user_search')
                    directory_page = int(st.number_input('参加者一覧のページ（50人ずつ）', min_value=1, value=1, step=1, key='admin_directory_page'))
                    participants = reader.participants(search, directory_page)
                    if not participants:
                        st.info('該当する参加者はいません。検索条件・ページを確認してください。')
                        continue
                    profiles = {p['user_id']: p for p in participants}
                    uid = st.selectbox('管理対象の参加者', list(profiles), format_func=lambda u: partner_label(u, profiles[u]), key='admin_participant')
                    st.write(partner_label(uid, profiles[uid]))
                    st.caption('基本プロフィール・Big Five')
                    profile = reader.page('app.participants',user_id=uid,size=1)['rows']
                    if profile:
                        st.html(details_html(record_details(profile[0],naive_zone,utc)))
                    st.caption('話し方の現在設定')
                    if 'app.speech_style_profiles' in reader.catalog():
                        style = reader.page('app.speech_style_profiles',user_id=uid,size=1)['rows']
                        if style:
                            st.html(details_html(record_details(style[0],naive_zone,utc)))
                        else:
                            st.caption('話し方は未設定（既定：標準的）')
                    from experiment_results import render_usage
                    render_usage(reader.experiment_usage(uid))
                    if st.button('実験ニュース評価データの学習取り込み・結果を開く',key='admin_open_evaluation_import'):
                        st.session_state.experiment_target = uid
                        st.session_state.admin_console = False
                        st.session_state.admin_experiment = True
                        st.rerun()
                    st.caption('利用状況（保存済み履歴・全期間）')
                    counts = reader.history_counts(uid, naive_zone)
                    from history_presentation import usage_summary
                    st.dataframe(usage_summary(counts),hide_index=True,width='stretch',
                                 column_config={'項目':st.column_config.TextColumn(width='large'),
                                                '件数':st.column_config.NumberColumn(format='%d',width='small')})
                    st.caption('保存済み履歴のみを集計。プロフィール変更回数は履歴未保存のため含みません。ニュース意見訂正は回答・訂正の保存件数。価値観は評価・補足・追加登録・共通価値観への回答を含みます。')
                    render_history(reader, 'admin_individual_history', user_id=uid, start=start, end=end, naive_zone=naive_zone, utc=utc)
                    datasets = {'現在の個別価値観':'app.current_individual_values','現在の共通価値観':'app.current_common_values',
                                '個別価値観の保存原本':'app.individual_values','共通価値観の保存原本':'app.common_values',
                                '現在のRAG記憶':'rag.pgvector_searchable','RAG記憶の保存履歴':'rag.pgvector_versions',
                                '旧RAG記憶の保存原本':'rag.pinecone_archive','RAG文書の保存状態':'rag.documents'}
                    choices = {label:table for label,table in datasets.items() if table in reader.catalog()}
                    if choices:
                        label = st.selectbox('価値観・記憶の保存状態',list(choices),key='admin_user_dataset')
                        render_current_records(reader,choices[label],label,uid,start=start,end=end,naive_zone=naive_zone,utc=utc)
                elif index == 3:
                    table = st.selectbox('研究関連テーブル', list(reader.catalog()), key='admin_export_table')
                    render_export_table(reader,table,start=start,end=end,naive_zone=naive_zone,utc=utc)
                else:
                    counts = reader.job_counts()
                    for table, statuses in counts.items():
                        st.write(table)
                        a, b, c = st.columns(3)
                        a.metric('未処理・実行中', sum(statuses.get(s, 0) for s in ('pending', 'running', 'retry', 'processing')))
                        b.metric('成功', sum(statuses.get(s, 0) for s in ('succeeded', 'synced', 'done')))
                        c.metric('失敗・再試行待ち', sum(statuses.get(s, 0) for s in ('dead', 'failed', 'retry')))
                        st.json(statuses)
                    if not counts:
                        st.info('同期ジョブ用テーブルがありません。')
                        continue
                    table = st.selectbox('ジョブの保存先', list(counts), key='admin_jobs_table')
                    st.caption('updated_at列はありません。作成・完了・次回実行日時と試行回数、保存済みのエラーコードを表示します。未保存の処理結果や更新日時は補いません。')
                    render_page(reader, table, 'admin_jobs', start=start, end=end, naive_zone=naive_zone, utc=utc)
            except Exception:
                st.error('研究データを取得できませんでした。選択した表の日時項目・DB接続・権限を確認してください。空データとしては扱いません。')
