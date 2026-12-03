"""Independent administrator screen; never enters participant learning UI."""
from copy import deepcopy
from datetime import datetime, time
import uuid
import logging
from zoneinfo import ZoneInfo
import streamlit as st
from access_control import require_admin
from experiment_store import ExperimentStore, CHECKPOINTS
from experiment_protocol import (THEMES, now, prepare_news, predict_news, prepare_dialogue,
                                 generate_dialogue, news_metrics)
from research_data import csv_bytes, clean

JST = ZoneInfo('Asia/Tokyo')
LOG = logging.getLogger(__name__)


def rating(label, key, value=None):
    options = ['未評価',1,2,3,4,5,'評価不可']
    selected = st.selectbox(label,options,index=options.index(value) if value in options else 0,key=key)
    return selected


def normalized_rating(value):
    if value=='未評価':
        raise ValueError('未評価の項目があります。評価または「評価不可」を選択してください。')
    return None if value=='評価不可' else value


def show_experiment_page():
    require_admin()
    st.subheader('実験モード')
    st.caption('評価専用・学習なし。通常の訂正・価値観・RAG・同期ジョブには保存しません。')
    store = ExperimentStore()
    try:
        if not store.ready():
            st.info('実験用DBの準備が必要です。EXPERIMENT_MODE.md の手順で007マイグレーションを適用してください。本番DBには未適用です。')
            return
        setup,news,dialogue,results = st.tabs(['設定・開始','ニュース評価','対話評価','結果・CSV'])
        with setup:
            configure(store)
        runs = store.runs()
        if not runs:
            with news: st.info('「設定・開始」で実験を作成してください。')
            return
        by_id = {str(r['experiment_id']):r for r in runs}
        current = st.session_state.get('experiment_active')
        if current not in by_id:
            current = next(iter(by_id))
        # Selection outside tabs ensures one canonical experiment/checkpoint.
        selected = st.selectbox('作業する実験',list(by_id),index=list(by_id).index(current),
            format_func=lambda k:f"{by_id[k]['name']}｜{by_id[k]['user_id']}｜{k[:8]}",key='experiment_run_selection')
        run = by_id[selected]
        checkpoints = store.checkpoints(selected)
        if not checkpoints:
            with news: st.info('評価時点を登録してください。')
        else:
            point = st.selectbox('作業する評価時点',[c['checkpoint'] for c in checkpoints],key='experiment_point_selection')
            checkpoint = next(c for c in checkpoints if c['checkpoint']==point)
            with news: news_ui(store,run,point,checkpoint)
            with dialogue: dialogue_ui(store,run,point,checkpoint)
        with results:
            results_ui(store,runs)
    except PermissionError:
        st.error('管理者権限が必要、または評価中の学習保存が拒否されました。')
    except ValueError as exc:
        st.warning(str(exc))  # Only locally validated, non-SDK messages.
    except Exception as exc:
        LOG.warning('experiment.failed error_type=%s',type(exc).__name__)
        st.error('実験処理に失敗しました。接続・マイグレーション・AIサービスの設定を確認して再試行してください。保存済みの評価は維持されます。')


def configure(store):
    participants = store.participants()
    if not participants:
        st.info('先に通常画面で参加者を登録してください。')
        return
    names = {r['user_id']:r['display_name'] for r in participants}
    uid = st.selectbox('実験対象の参加者',list(names),
        format_func=lambda k:f'{names[k] or k}（{k}）',key='experiment_target')
    counts = store.counts(uid)
    a,b,c = st.columns(3)
    a.metric('ニュース回答',counts['answers']); b.metric('価値観フィードバック',counts['feedback'])
    c.metric('既存RAG記憶',counts['rag_memories'])
    st.caption(counts['count_condition'])
    if counts['rag_memories']:
        st.warning('このIDには既存のRAG記憶があります。初期状態を区別する場合は新規参加者IDを使用してください。')
    st.session_state.setdefault('experiment_create_id',str(uuid.uuid4()))
    with st.form('experiment_create_form'):
        name = st.text_input('実験名',max_chars=160,key='experiment_name')
        col1,col2 = st.columns(2)
        date = col1.date_input('実験開始日（JST）',key='experiment_start_date')
        clock = col2.time_input('開始時刻（JST）',value=None if 'experiment_start_time' in st.session_state else time(9),key='experiment_start_time')
        baseline = st.number_input('開始時点の累計ニュース訂正回数（手動）',min_value=0,step=1,key='experiment_baseline')
        memo = st.text_area('メモ（任意）',key='experiment_memo')
        if st.form_submit_button('実験を作成',type='primary'):
            eid = store.create(st.session_state.experiment_create_id,name,uid,
                datetime.combine(date,clock,tzinfo=JST),int(baseline),memo)
            st.session_state.experiment_active = eid
            st.session_state.experiment_create_id = str(uuid.uuid4())
            st.success('実験を作成しました。')
            st.rerun()
    runs = store.runs()
    if not runs: return
    lookup = {str(r['experiment_id']):r for r in runs}
    eid = st.selectbox('評価時点を登録する実験',list(lookup),
        format_func=lambda k:f"{lookup[k]['name']}（{lookup[k]['user_id']}）",key='experiment_checkpoint_run')
    run = lookup[eid]
    with st.form('experiment_checkpoint_form'):
        point = st.selectbox('評価時点',list(CHECKPOINTS),format_func=lambda p:f'{p}：追加訂正{CHECKPOINTS[p]}回',key='experiment_checkpoint')
        count = st.number_input('現在の累計ニュース訂正回数（手動）',min_value=0,step=1,key='experiment_cumulative')
        if st.form_submit_button('この時点の評価を開始'):
            additional = count-run['baseline_corrections']
            if additional != CHECKPOINTS[point]:
                raise ValueError(f"{point}は追加{CHECKPOINTS[point]}回です。開始時点の累計{run['baseline_corrections']}回からの追加回数を確認してください。")
            store.checkpoint(eid,point,int(count),store.counts(run['user_id']))
            st.session_state.experiment_active = eid
            st.success('評価時点を登録しました。')
            st.rerun()


def news_ui(store,run,point,checkpoint):
    slot = st.selectbox('評価ニュース',range(1,6),format_func=lambda n:f'{n} / 5件目',key='experiment_news_slot')
    prefix = f"experiment_news_{run['experiment_id']}_{point}_{slot}"
    item = store.item(run['experiment_id'],point,'news',slot)
    if not item:
        articles = store.news(run['user_id'])
        if not articles:
            st.info('保存済みの記事がありません。通常のニュース取得処理で準備してください。'); return
        idx = st.selectbox('記事',range(len(articles)),format_func=lambda i:articles[i]['title'],key=prefix+'_article')
        st.write(articles[idx]['summary'] or articles[idx]['ai_summary'])
        if st.button('意見候補を準備',key=prefix+'_prepare'):
            with st.spinner('意見候補を生成中…'): prepare_news(store,run,point,slot,articles[idx])
            st.rerun()
        return
    data = deepcopy(item['data'])
    st.markdown('#### '+data['news']['title'])
    st.write(data['news']['summary'] or data['news'].get('ai_summary',''))
    from opinion_structure import opinion_options
    options = opinion_options(data['candidates'])
    if not data.get('actual'):
        st.caption('AIの予測を見る前に、あなたの意見と理由を記録してください。')
        with st.container():
            selected = st.radio('あなたの意見',[*options,'none'],index=None,
                format_func=lambda k: options.get(k,'該当する意見がない'),key=prefix+'_answer')
            custom = st.text_area('該当しない場合の意見',key=prefix+'_custom')
            reason = st.text_area('あなたの判断理由',key=prefix+'_reason')
            if st.button('本人回答を確定',key=prefix+'_confirm_answer'):
                data['actual'] = {'opinion_id':selected,'opinion_text':options.get(selected,custom.strip()),
                                  'custom_opinion':custom.strip(),'reason':reason.strip(),'answered_at':now()}
                store.save(run['experiment_id'],point,'news',slot,data,item)
                st.rerun()
        return
    st.write('本人回答：'+data['actual']['opinion_text'])
    st.write('判断理由：'+data['actual']['reason'])
    if not data.get('prediction'):
        if st.button('AIの予測を生成・表示',key=prefix+'_predict'):
            with st.spinner('予測中…'): predict_news(store,run,item)
            st.rerun()
        return
    st.info('AIの予測：'+data['prediction']['predicted_opinion_text'])
    st.write('AIの予測理由：'+data['prediction']['prediction_reason'])
    metrics = news_metrics(data)
    st.write('意見一致：'+('一致' if metrics['opinion_match'] else '不一致'))
    if metrics['axis_distance'] is not None: st.caption(f"主軸の位置の差：{metrics['axis_distance']}")
    if item['completed']:
        st.success('保存済み'); st.write('理由の一致度：'+str(data['reason_score'] or '評価不可')); st.write(data.get('comment','')); return
    with st.container():
        value = rating('判断理由の一致度（1〜5）',prefix+'_score',data.get('reason_score'))
        comment = st.text_area('評価コメント（任意）',value=data.get('comment',''),key=prefix+'_comment')
        if st.button('ニュース評価を保存',type='primary',key=prefix+'_save_rating'):
            data.update(reason_score=normalized_rating(value),comment=comment,evaluated_at=now())
            store.save(run['experiment_id'],point,'news',slot,data,item,completed=True)
            st.rerun()


def dialogue_ui(store,run,point,checkpoint):
    slot = st.selectbox('評価テーマ',[1,2,3],format_func=lambda n:THEMES[list(THEMES)[n-1]],key='experiment_dialogue_slot')
    prefix = f"experiment_dialogue_{run['experiment_id']}_{point}_{slot}"
    item = store.item(run['experiment_id'],point,'dialogue',slot)
    if not item:
        theme = st.text_input('テーマ',value=['横浜DeNAの若手選手をどのように起用すべきか','就職先を選ぶ際に何を重視するか','未使用ニュースから選びます'][slot-1],disabled=slot==3,key=prefix+'_theme')
        opponent = st.text_input('相手AIの設定',value='意見を決めつけず、具体的な質問をする対話相手',key=prefix+'_opponent')
        if st.button('このテーマを準備',key=prefix+'_prepare'):
            articles = store.news(run['user_id'],random_unused=True) if slot==3 else []
            news = articles[0] if articles else None
            if slot==3 and not news: raise ValueError('過去の選択・回答・訂正・実験使用を除外すると、未使用の記事がありません。')
            prepare_dialogue(store,run,point,slot,news['title'] if news else theme,opponent,news)
            st.rerun()
        return
    data = deepcopy(item['data'])
    st.markdown('#### '+data['theme'])
    for message in data['messages']:
        st.write(f"{message['turn']}. {'本人の分身AI' if message['role']=='self' else '相手AI'}")
        st.write(message['content'])
    if len(data['messages'])<6:
        if st.button('6発言を生成（途中なら続きから）',key=prefix+'_generate'):
            with st.spinner('対話を生成中…'): generate_dialogue(store,run,item)
            st.rerun()
        return
    st.caption('1：大きく異なる／2：重要な点が異なる／3：共通点はある／4：おおむね近い／5：自分の発言として違和感がない。評価不可は平均から除外します。')
    if item['completed']:
        st.success('保存済み')
        for turn,r in data['ratings'].items():
            st.write(f'{turn}番目の発言'); st.table([{'項目':k,'評価・コメント':str(v) if v is not None else '評価不可'} for k,v in r.items()])
        return
    ratings = {}
    with st.container():
        for turn in ('2','4','6'):
            st.markdown(f'**{turn}番目：本人の分身AI**')
            st.write(data['messages'][int(turn)-1]['content'])
            a,b,c = st.columns(3)
            with a: conclusion = rating('結論の一致',prefix+turn+'_conclusion')
            with b: reason = rating('判断理由の一致',prefix+turn+'_reason')
            with c: likeness = rating('発言の本人らしさ',prefix+turn+'_likeness')
            comment = st.text_area('評価コメント（任意）',key=prefix+turn+'_comment')
            ratings[turn] = dict(conclusion=conclusion,reason=reason,likeness=likeness,comment=comment)
        if st.button('対話評価を保存',type='primary',key=prefix+'_save_rating'):
            for r in ratings.values():
                for key in ('conclusion','reason','likeness'): r[key] = normalized_rating(r[key])
            data.update(ratings=ratings,evaluated_at=now())
            store.save(run['experiment_id'],point,'dialogue',slot,data,item,completed=True)
            st.rerun()


def results_ui(store,runs):
    a,b = st.columns(2)
    ids = {str(r['experiment_id']):r for r in runs}
    eid = a.selectbox('実験ID',list(ids),format_func=lambda k:f"{ids[k]['name']}｜{k}",key='experiment_result_run')
    participants = sorted({r['user_id'] for r in runs})
    uid = b.selectbox('参加者',['すべて',*participants],key='experiment_result_uid')
    a,b = st.columns(2)
    point = a.selectbox('時点',['すべて',*CHECKPOINTS],key='experiment_result_point')
    kind = b.selectbox('種別',['すべて','news','dialogue'],key='experiment_result_kind')
    filters = (eid,uid,point,kind)
    if st.session_state.get('experiment_result_filters')!=filters:
        st.session_state.experiment_result_filters=filters
        st.session_state.experiment_result_page=1
    page = st.session_state.get('experiment_result_page',1)
    rows,total = store.results(eid,None if uid=='すべて' else uid,None if point=='すべて' else point,None if kind=='すべて' else kind,page)
    st.caption(f'{(page-1)*25+1 if total else 0}–{min(page*25,total)} / 全{total}件（下書きを含む）')
    st.download_button('このページをCSV出力',csv_bytes(rows),'experiment-evaluations.csv','text/csv',key='experiment_csv')
    # One run has at most 4*(5+3)=32 slots; fetch export in the same bounded DB
    # pages instead of adding an unbounded cross-experiment query.
    export_rows = []
    for export_page in range(1,(total+24)//25+1):
        part,_ = store.results(eid,None if uid=='すべて' else uid,None if point=='すべて' else point,
                              None if kind=='すべて' else kind,export_page)
        export_rows.extend(part)
    st.download_button('絞り込んだ評価をすべてCSV出力',csv_bytes(export_rows),'experiment-all-evaluations.csv','text/csv',key='experiment_all_csv')
    for row in rows:
        d=row['data']; title=d.get('theme') or d.get('news',{}).get('title','')
        with st.expander(f"{row['checkpoint']}｜{row['evaluation_type']} {row['slot']}｜{title}｜{'保存済み' if row['completed'] else '途中'}"):
            # Full saved payload incl. answer, reason, transcript, conditions and timestamps.
            st.json(clean(row),expanded=False)
    left,right = st.columns(2)
    if left.button('前へ',disabled=page<=1,key='experiment_results_prev'):
        st.session_state.experiment_result_page=page-1; st.rerun()
    if right.button('次へ',disabled=page*25>=total,key='experiment_results_next'):
        st.session_state.experiment_result_page=page+1; st.rerun()
    st.markdown('#### 時点・テーマ別の比較（選択した実験・参加者、確定済み評価）')
    summary=store.aggregates(eid,None if uid=='すべて' else uid)
    st.dataframe([{k:('未評価' if v is None else v) for k,v in r.items()} for r in summary],hide_index=True,width='stretch')
    st.download_button('比較結果をCSV出力',csv_bytes(summary),'experiment-comparison.csv','text/csv',key='experiment_summary_csv')
