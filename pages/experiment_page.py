"""Independent administrator screen; never enters participant learning UI."""
from copy import deepcopy
import logging
import streamlit as st
from access_control import require_admin
from experiment_store import ExperimentStore, CHECKPOINTS
from experiment_protocol import (THEMES, now, prepare_news, predict_news, prepare_dialogue,
                                 generate_dialogue, news_metrics)

LOG = logging.getLogger(__name__)


# ratingの処理を実行する関数
def rating(label, key, value=None):
    options = ['未評価',1,2,3,4,5,'評価不可']
    selected = st.selectbox(label,options,index=options.index(value) if value in options else 0,key=key)
    return selected


# normalized_ratingの処理を実行する関数
def normalized_rating(value):
    if value=='未評価':
        raise ValueError('未評価の項目があります。評価または「評価不可」を選択してください。')
    return None if value=='評価不可' else value


# 本人の保存済み進捗から実験画面を表示する関数
def show_experiment_page():
    from access_control import actor, is_admin, admin_subject
    from contextlib import nullcontext
    from experiment_evaluation import EvaluationExperimentStore
    uid = actor()
    if not uid:
        require_admin()
        people = ExperimentStore().participants()
        if not people:
            st.info('先に参加者を登録してください。')
            return
        names = {p['user_id']: p.get('display_name') or p['user_id'] for p in people}
        uid = st.selectbox('実験対象の参加者', list(names), format_func=lambda k: names[k]+'（'+k+'）', key='experiment_target')
    with (admin_subject(uid) if is_admin() else nullcontext()):
        _show_automatic_experiment(EvaluationExperimentStore(user_id=uid), uid)


# 淡い黄色の画面と次に行う作業を描画する関数
def _show_automatic_experiment(store, uid):
    from experiment_ui import render_progress, render_results
    from ui_common import inject_custom_css
    inject_custom_css()
    st.subheader('実験モード')
    st.markdown('<style>.stApp,[data-testid="stAppViewContainer"],html,body {background:#FFFBE6!important;} [data-testid="stHeader"] {background:#FFFBE6!important;}</style>', unsafe_allow_html=True)
    if st.button('通常モードへ戻る（実験を一時中断）', key='experiment_pause'):
        st.session_state.app_mode = None
        st.session_state.admin_experiment = False
        st.session_state.admin_console = False
        if not st.session_state.get('user_id'):
            # Admin-only sessions return to management without impersonating a participant.
            st.session_state.admin_console = True
        st.rerun()
    try:
        if not store.ready():
            st.info('実験用DBの準備が必要です。007・009・010・011の適用手順を EXPERIMENT_MODE.md で確認してください。')
            return
        run = store.ensure_run(uid)
        state, rows = store.state(run['experiment_id'])
        previous = st.session_state.get('experiment_stage_notice_'+str(run['experiment_id']))
        current = (state['phase'],state['point'])
        if previous and previous != current:
            st.success('次の段階に進みました。下の案内に沿って続けてください。')
        st.session_state['experiment_stage_notice_'+str(run['experiment_id'])] = current
        render_progress(uid, state)
        from experiment_results import render_usage
        render_usage(store.usage(uid))
        work, results = st.tabs(['実験を進める','結果・CSV'])
        with work:
            if state['phase'] == 'complete':
                st.success('T0〜T3の全評価が完了しました。実験は終了です。')
            elif state['phase'] == 'ready':
                if state['point']=='T0':
                    store.ensure_checkpoint(run,state)
                    st.rerun()
                st.success('直前の評価が完了しました。通常モードで自由に学習し、準備ができた時点で次の評価を開始してください。')
                st.caption('開始すると、その時点の利用件数・取り込み件数・同期状況を固定して記録します。')
                if st.button(state['point']+'の評価を開始',key='experiment_start_point',type='primary'):
                    store.start_checkpoint(run['experiment_id'],state['point'])
                    st.rerun()
            else:
                pending_news = next((i for i in range(1,6) if not any(r['checkpoint']==state['point'] and r['evaluation_type']=='news' and r['slot']==i and r['completed'] for r in rows)), None)
                if pending_news:
                    st.subheader(f"{state['point']}｜ニュース評価 {pending_news} / 5")
                    news_ui(store,run,state['point'],{},slot=pending_news)
                else:
                    slot = next(i for i in range(1,4) if not any(r['checkpoint']==state['point'] and r['evaluation_type']=='dialogue' and r['slot']==i and r['completed'] for r in rows))
                    st.subheader(f"{state['point']}｜対話評価 {slot} / 3")
                    dialogue_ui(store,run,state['point'],{},slot=slot)
        with results:
            render_results(store,run,state,rows)
    except PermissionError:
        st.error('本人の実験だけを操作できます。評価中の学習保存は許可されません。')
    except ValueError as exc:
        st.warning(str(exc))
    except Exception as exc:
        LOG.warning('experiment.failed error_type=%s',type(exc).__name__)
        st.error('処理に失敗しました。保存済みの内容は維持されています。接続と設定を確認して再試行してください。')


# news_uiの処理を実行する関数
def news_ui(store,run,point,checkpoint,slot=None):
    slot = slot or st.selectbox('評価ニュース',range(1,6),format_func=lambda n:f'{n} / 5件目',key='experiment_news_slot')
    prefix = f"experiment_news_{run['experiment_id']}_{point}_{slot}"
    item = store.item(run['experiment_id'],point,'news',slot)
    if not item:
        articles = store.news(run['user_id'])
        if not articles:
            st.info('保存済みの記事がありません。通常のニュース取得処理で準備してください。'); return
        idx = st.selectbox('記事',range(len(articles)),format_func=lambda i:articles[i]['title'],key=prefix+'_article')
        from experiment_ui import render_article
        render_article(articles[idx])
        if st.button('意見候補を準備',key=prefix+'_prepare'):
            with st.spinner('意見候補を生成中…'): prepare_news(store,run,point,slot,articles[idx])
            st.rerun()
        return
    data = deepcopy(item['data'])
    from experiment_ui import render_article
    render_article(data['news'])
    from opinion_structure import opinion_options
    options = opinion_options(data['candidates'])
    if not data.get('actual'):
        st.caption('AIの予測を見る前に、あなたの意見と理由を記録してください。')
        with st.container():
            from participant_ui import render_opinion_selector
            saved_draft = data.get('reason_draft',{})
            if prefix+'_answer' not in st.session_state and saved_draft.get('opinion_id'):
                st.session_state[prefix+'_answer'] = saved_draft['opinion_id']
                if saved_draft['opinion_id'] in [str(i) for i in range(1,8)]:
                    st.session_state[prefix+'_answer_position'] = int(saved_draft['opinion_id'])
            if prefix+'_custom' not in st.session_state and saved_draft.get('opinion_id') == 'none':
                st.session_state[prefix+'_custom'] = saved_draft.get('opinion_text','')
            selected = render_opinion_selector(data['candidates'],prefix+'_answer',developer=False)
            custom = st.text_area('該当しない場合の意見',key=prefix+'_custom') if selected == 'none' else ''
            opinion = options.get(selected,custom.strip())
            draft = data.get('reason_draft',{})
            same = draft.get('opinion_id') == selected and draft.get('opinion_text') == opinion
            draft = draft if same else {}
            free_reason = st.text_area('あなたの判断理由（任意）',
                                       value=data.get('reason_draft',{}).get('free_reason',''),
                                       key=prefix+'_free_reason')
            st.caption('理由は自由に入力できます。迷ったときはAIの候補も利用できます（任意）。')
            if not draft.get('candidates') and st.button('判断理由の候補を作る',key=prefix+'_prepare_reasons',disabled=not bool(opinion)):
                from experiment_protocol import generate_reason_candidates
                with st.spinner('判断理由の候補を生成中…'):
                    reasons = generate_reason_candidates(data['news'],opinion)
                data['reason_draft'] = dict(opinion_id=selected,opinion_text=opinion,candidates=reasons,
                                            selected_reasons=[],other_selected=False,other_text='',free_reason=free_reason)
                store.save(run['experiment_id'],point,'news',slot,data,item)
                st.rerun()
            candidates = draft.get('candidates',[])
            # Include the answer and candidates in the widget identity so a changed
            # answer never inherits selections belonging to a different opinion.
            import hashlib
            token = hashlib.sha256(repr((selected,opinion,candidates)).encode()).hexdigest()[:16]
            chosen = st.multiselect('あなたの判断理由（任意・複数選択可）',candidates+['その他'],
                default=draft.get('selected_reasons',[])+(['その他'] if draft.get('other_selected') else []),
                key=prefix+'_reasons_'+token) if candidates else []
            other = st.text_area('その他の判断理由（任意）',value=draft.get('other_text',''),
                                key=prefix+'_other_'+token) if 'その他' in chosen else ''
            selected_reasons = [r for r in candidates if r in chosen]
            current = dict(opinion_id=selected,opinion_text=opinion,candidates=candidates,
                           selected_reasons=selected_reasons,other_selected='その他' in chosen,other_text=other,free_reason=free_reason)
            # Persist each edited draft; prediction remains unavailable until the
            # separate confirmation below. Reopening a browser restores the draft.
            if opinion and current != data.get('reason_draft'):
                data['reason_draft'] = current
                item = store.save(run['experiment_id'],point,'news',slot,data,item)
            if st.button('本人回答を確定',key=prefix+'_confirm_answer'):
                if not opinion:
                    raise ValueError('意見を選択し、該当しない場合は意見を入力してください。')
                data['actual'] = {'opinion_id':selected,'opinion_text':opinion,
                                  'custom_opinion':custom.strip(),
                                  'reason': '\n'.join(([free_reason.strip()] if free_reason.strip() else [])+selected_reasons+([other.strip()] if other.strip() else [])),
                                  'free_reason':free_reason.strip(),
                                  'reason_candidates':candidates,'selected_reasons':selected_reasons,
                                  'other_selected':'その他' in chosen,'other_reason':other.strip(),'answered_at':now()}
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


# dialogue_uiの処理を実行する関数
def dialogue_ui(store,run,point,checkpoint,slot=None):
    slot = slot or st.selectbox('評価テーマ',[1,2,3],format_func=lambda n:THEMES[list(THEMES)[n-1]],key='experiment_dialogue_slot')
    prefix = f"experiment_dialogue_{run['experiment_id']}_{point}_{slot}"
    item = store.item(run['experiment_id'],point,'dialogue',slot)
    if not item:
        theme = st.text_input('テーマ',value=['横浜DeNAの若手選手をどのように起用すべきか','就職先を選ぶ際に何を重視するか','未使用ニュースから選びます'][slot-1],disabled=slot==3,key=prefix+'_theme')
        from experiment_protocol import FIXED_OPPONENT
        opponent = FIXED_OPPONENT
        st.caption('対話相手：中立的な意見交換型AI（全テーマ共通）')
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
        with st.chat_message('user' if message['role']=='self' else 'assistant'):
            st.caption(f"{message['turn']}. " + ('本人の分身AI' if message['role']=='self' else '中立的な意見交換型AI'))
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
