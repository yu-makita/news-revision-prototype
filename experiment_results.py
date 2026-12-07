"""評価結果と開始時の学習状態を結び付ける表示・追加列。"""
import streamlit as st
from experiment_protocol import aggregate
from experiment_store import CHECKPOINTS

SNAPSHOT_FIELDS = ('evaluation_started_at','news_usage','dialogue_usage','dialogue_corrections',
                   'news_corrections','imported_evaluations','rag_sync','usage_tracking_started_at',
                   'observed_news_usage','observed_dialogue_usage','registered_imports','news_text_corrections','usage_definition')


# 過去の状態を現在値やゼロで補完せずCSV用の追加列を作成する関数
def snapshot_columns(snapshot):
    return {key: snapshot.get(key) if snapshot.get(key) is not None else '不明' for key in SNAPSHOT_FIELDS}


# 既存比較列を維持して各時点の固定学習状況を追加する関数
def comparison_rows(rows, checkpoints):
    points={r['checkpoint']:r.get('snapshot',{}) for r in checkpoints}
    return [dict(row,**snapshot_columns(points.get(row['時点'],{}))) for row in aggregate(rows)]


# 既存の評価原本列を残して学習スナップショット列を追加する関数
def evaluation_rows(rows, checkpoints):
    points={r['checkpoint']:r.get('snapshot',{}) for r in checkpoints}
    result=[]
    for row in rows:
        d=row['data'];actual=d.get('actual',{});prediction=d.get('prediction',{})
        result.append(dict(row,**snapshot_columns(points.get(row['checkpoint'],{})),
            evaluation_recorded_at=d.get('evaluated_at') or (row.get('updated_at') if row.get('completed') else None),
            evaluation_subject=d.get('news',{}).get('title') or d.get('theme',''),
            participant_opinion=actual.get('opinion_text',''),participant_reason=actual.get('reason',''),
            participant_selected_reasons=actual.get('selected_reasons',[]),participant_free_reason=actual.get('free_reason',''),
            ai_prediction=prediction.get('predicted_opinion_text',''),ai_prediction_reason=prediction.get('prediction_reason',''),
            dialogue_messages=d.get('messages',[]),dialogue_ratings=d.get('ratings',{}),
            news_reason_score=d.get('reason_score'),evaluation_comment=d.get('comment','')))
    return result


# 参加者の通常利用件数と記録の範囲を簡潔に表示する関数
def render_usage(usage):
    if not isinstance(usage,dict):
        return
    a,b,c,d,e=st.columns(5)
    for column,label,key in ((a,'ニュース推薦モード利用回数','news_usage'),(b,'ニュース意見訂正数','news_corrections'),
                             (c,'対話モード利用回数','dialogue_usage'),(d,'対話モード訂正数','dialogue_corrections'),
                             (e,'実験データ取り込み件数','imported_evaluations')):
        value=usage.get(key)
        column.metric(label,value if value is not None else '不明')
    st.caption('取り込み件数は同期成功済み。取り込み登録数：'+str(usage.get('registered_imports','不明'))+'件。ニュース意見訂正数は選択回答を含む保存済み記録数（同一IDは重複除外）。対話訂正数は保存済み原本件数です。')
    st.caption('利用回数は最終保存済みの記録を重複排除して集計し、途中離脱は含めません。過去の訂正なし保存対話は記録がないため復元できず、対話利用回数は確認できた保存済みセッション数です。')


# 点数と同じ時点の学習量および開始後の操作を比較表示する関数
def render_learning_comparison(summary,store,run,checkpoints):
    st.subheader('評価開始時の学習状態とニュース評価')
    news=[r for r in summary if r['種類']=='ニュース']
    labels={'evaluation_started_at':'評価開始日時','news_usage':'ニュース利用回数','dialogue_usage':'対話利用回数',
            'dialogue_corrections':'対話訂正数','news_corrections':'ニュース意見訂正数','news_text_corrections':'ニュース文章の訂正数','imported_evaluations':'評価データ取り込み件数',
            'match':'意見一致率','axis_distance':'平均主軸位置差','reason':'理由一致度',
            'match_n':'意見評価件数','axis_distance_n':'位置差の有効件数','reason_n':'理由評価件数'}
    st.dataframe([{'評価時点':r['時点'],**{label:r.get(k) if r.get(k) is not None else '未評価' for k,label in labels.items()}}
                  for r in news],hide_index=True,width='stretch')
    st.caption('利用件数は評価開始時に固定。未評価は0点に含めず、過去の未保存情報は不明と表示します。日時は保存済みUTCオフセット付きです。')
    for point in checkpoints:
        start=point.get('snapshot',{}).get('evaluation_started_at')
        if start:
            with st.expander(point['checkpoint']+'｜開始時の同期状況・開始後の学習操作'):
                st.write('開始時の同期状況',point['snapshot'].get('rag_sync',{}))
                page_key='experiment_activity_'+str(run['experiment_id'])+'_'+point['checkpoint']
                page=st.session_state.get(page_key,1)
                changes=store.activity_after(run['experiment_id'],start,page=page)
                st.dataframe(changes,hide_index=True,width='stretch') if changes else st.caption('このページに保存済み学習操作はありません。')
                left,right=st.columns(2)
                if left.button('前の操作',key=page_key+'_prev',disabled=page<=1):
                    st.session_state[page_key]=page-1;st.rerun()
                if right.button('次の操作',key=page_key+'_next',disabled=len(changes)<25):
                    st.session_state[page_key]=page+1;st.rerun()


# 保存済み取り込みとジョブ結果を画面上の状態に分類する関数
def import_status(row):
    if not row.get('imported_at'):
        return '未取り込み'
    if row.get('synced_at') or row.get('sync_status')=='succeeded':
        return '同期完了'
    return {'pending':'同期待ち','running':'同期中','retry':'同期失敗（再試行待ち）','dead':'同期失敗'}.get(row.get('sync_status'),'同期状態不明')


# 未取り込みと同期中失敗と完了済み履歴を分ける関数
def import_groups(rows):
    return ([r for r in rows if import_status(r)=='未取り込み'],
            [r for r in rows if import_status(r) not in ('未取り込み','同期完了')],
            [r for r in rows if import_status(r)=='同期完了'])


# 任意にチェックした評価IDだけを本人回答の一覧から取得する関数
def checked_evaluations(rows, edited):
    allowed={str(r['evaluation_id']) for r in rows if import_status(r)=='未取り込み'}
    return [r['評価ID'] for r in edited if r.get('選択') is True and r.get('評価ID') in allowed]


# ニュースの個別選択と状態一覧と完了履歴を管理者だけに表示する関数
def render_imports(store,run):
    from access_control import require_admin
    import hashlib
    require_admin()
    with st.expander('実験ニュース評価データの学習取り込み'):
        st.caption('対象：'+run['user_id']+'｜'+run['name'])
        points=st.multiselect('取り込む評価時点',list(CHECKPOINTS),default=list(CHECKPOINTS),key='experiment_import_points_'+str(run['experiment_id']))
        rows=store.import_preview(run['experiment_id'],points)
        pending,processing,finished=import_groups(rows)
        st.write(f'未取り込み {len(pending)}件／同期待ち・失敗 {len(processing)}件／同期完了 {len(finished)}件')
        st.caption('本人が確定したニュース回答だけが対象です。候補から選ぶまで理由候補は本人情報になりません。評価途中の取り込みは、その後の評価条件に影響します。')
        ids={str(r['evaluation_id']) for r in pending}
        prefix='experiment_import_'+str(run['experiment_id'])
        selection_key=prefix+'_selection'
        selected=set(st.session_state.get(selection_key,[])) & ids
        left,right=st.columns(2)
        if left.button('すべて選択',disabled=not pending,key=prefix+'_all'):
            selected=ids
            st.session_state[prefix+'_version']=st.session_state.get(prefix+'_version',0)+1
        if right.button('選択解除',disabled=not pending,key=prefix+'_clear'):
            selected=set()
            st.session_state[prefix+'_version']=st.session_state.get(prefix+'_version',0)+1
        st.subheader('未取り込みのニュース回答')
        if pending:
            table=[{'選択':str(r['evaluation_id']) in selected,'評価時点':r['checkpoint'],
                    'ニュースタイトル':r['data'].get('news',{}).get('title',''),
                    '本人の意見':r['payload']['opinion_text'],'判断理由・補足':r['payload']['reason'],
                    '評価ID':str(r['evaluation_id'])} for r in pending]
            identity=hashlib.sha256(repr((sorted(ids),st.session_state.get(prefix+'_version',0))).encode()).hexdigest()[:16]
            edited=st.data_editor(table,hide_index=True,width='stretch',num_rows='fixed',
                disabled=['評価時点','ニュースタイトル','本人の意見','判断理由・補足','評価ID'],
                column_config={'選択':st.column_config.CheckboxColumn('選択',width='small'),'評価ID':None},
                key=prefix+'_table_'+identity)
            chosen=checked_evaluations(pending,edited)
        else:
            chosen=[]
            st.caption('この条件に未取り込みのニュース回答はありません。')
        st.session_state[selection_key]=chosen
        st.write(str(len(chosen))+'件を選択中')
        confirm_key=prefix+'_confirm_'+hashlib.sha256(repr(sorted(chosen)).encode()).hexdigest()[:16]
        confirmed=st.checkbox('選択したニュースと件数を確認して取り込む',key=confirm_key,disabled=not chosen)
        if st.button('選択したニュース回答を一括取り込み',disabled=not chosen or not confirmed,key=prefix+'_execute'):
            count=store.import_evaluations(run['experiment_id'],points,chosen)
            st.session_state[selection_key]=[]
            st.success(str(count)+'件を保存し、同期ジョブを予約しました。')
            st.rerun()
        st.subheader('同期待ち・同期中・失敗')
        if processing:
            st.dataframe([{'評価時点':r['checkpoint'],'ニュースタイトル':r['data'].get('news',{}).get('title',''),
                '本人の回答':r['payload']['opinion_text'],'状態':import_status(r),
                '取り込み日時':str(r['imported_at']),'評価ID':str(r['evaluation_id'])} for r in processing],hide_index=True,width='stretch')
        else:
            st.caption('同期待ち・同期中・失敗の回答はありません。')
        if any(r['sync_status'] in ('retry','dead') for r in processing):
            if st.button('失敗した取り込み同期を再試行',key=prefix+'_retry'):
                store.retry_import_jobs(run['experiment_id'],points)
                st.rerun()
        st.subheader('取り込み済み履歴')
        if finished:
            st.dataframe([{'評価時点':r['checkpoint'],'ニュースタイトル':r['data'].get('news',{}).get('title',''),
                '本人の回答':r['payload']['opinion_text'],'判断理由・補足':r['payload']['reason'],
                '取り込み日時':str(r['imported_at']),'RAG同期完了日時':str(r['synced_at']),
                '取り込み元の評価ID':str(r['evaluation_id']),
                '取り込み時の評価時点':(r.get('progress') or {}).get('point','不明'),
                '取り込み時の進行状態':(r.get('progress') or {}).get('phase','不明')} for r in finished],hide_index=True,width='stretch')
            with st.expander('取り込み済み回答の原本を確認'):
                sources={str(r['evaluation_id']):r for r in finished}
                source_id=st.selectbox('確認する評価回答',list(sources),format_func=lambda k:sources[k]['checkpoint']+'｜'+sources[k]['data'].get('news',{}).get('title',''),key=prefix+'_source')
                from experiment_ui import render_result_detail
                render_result_detail(dict(sources[source_id],evaluation_type='news'))
        else:
            st.caption('この条件に同期完了済みの回答はありません。')
        if st.button('取り込み・同期状況を更新',key=prefix+'_refresh'):
            st.rerun()
