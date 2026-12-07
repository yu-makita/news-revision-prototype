"""通常UIを再利用する実験の学習画面と研究結果表示。"""
from copy import deepcopy
from urllib.parse import urlsplit
import pandas as pd
import streamlit as st
from experiment_protocol import aggregate, THEMES
from experiment_store import CHECKPOINTS
from research_data import csv_bytes


# 現在の段階と次の操作を常に表示する関数
def render_progress(uid, state):
    phase = state['phase']
    point = state['point']
    stage = ('学習フェーズ'+str(list(CHECKPOINTS).index(point))) if phase=='learning' else '実験完了' if phase=='complete' else point+'開始待ち' if phase=='ready' else point+'評価'
    st.caption('参加者ID：'+uid)
    st.write('**現在：'+stage+'**')
    st.write(' → '.join(('▶ ' if p==point else '')+p for p in CHECKPOINTS))
    a,b,c = st.columns(3)
    a.metric('ニュース評価',f"{state['news']} / 5")
    b.metric('対話評価',f"{state['dialogue']} / 3")
    c.metric('評価時点',point)
    if phase=='ready':
        st.info('次の評価は、開始ボタンを押すまで始まりません。通常モードへ戻って自由に学習できます。')
    elif phase=='evaluation':
        st.info('ニュース5件 → 対話3テーマの順に評価します。回答は管理者が明示的に取り込むまで学習に使いません。')
    st.progress(min(1.0,(list(CHECKPOINTS).index(point)+(1 if phase=='complete' else 0))/4))


# 通常ニュースと同じカード配色で記事を表示する関数
def render_article(news):
    with st.container(border=True):
        st.caption(news.get('category') or 'ニュース')
        title = str(news.get('title') or 'タイトルなし')
        url = str(news.get('url') or '')
        if urlsplit(url).scheme.lower() in ('http','https'):
            from html import escape
            st.markdown(f'<a href="{escape(url,quote=True)}" target="_blank" rel="noopener noreferrer" style="font-weight:700">{escape(title)}</a>',unsafe_allow_html=True)
        else:
            st.write('**'+title+'**')
        st.write(news.get('ai_summary') or news.get('summary') or '概要がありません。')


# 実験の学習枠で通常の生成と意見訂正UIを再利用する関数
def learning_ui(store, run, state):
    from participant_ui import render_news_list, render_opinion_selector, render_opinion_editor, render_reason_input, render_rating
    from opinion_generator import generate_opinion_candidates, predict_user_opinion
    from opinion_structure import opinion_options
    from review_generator import generate_review
    from database import get_user, get_speech_style
    item = store.learning_step(run['experiment_id'])
    d = deepcopy(item['data'])
    prefix = f"experiment_learning_{run['experiment_id']}_{item['step']}_"
    if not d.get('news'):
        if 'recommendation' not in d:
            from pages.home_page import select_balanced_10_news
            from news_recommender import recommend_from_saved_news
            articles = select_balanced_10_news(store.news(run['user_id']),store.learning_news_ids(run['experiment_id']),target_count=9)
            if not articles:
                st.info('学習に使える記事がありません。ニュース取得後に再開してください。')
                return
            if st.button('学習用ニュースを表示',type='primary',key=prefix+'recommend'):
                d['recommendation'] = recommend_from_saved_news(articles,user_profile=get_user(run['user_id']),user_id=run['user_id'])
                store.save_learning_draft(run['experiment_id'],item,d)
                st.rerun()
            return
        result = d['recommendation']
        articles = [result['recommended_news'],*result['other_news']]
        # 選択した記事を生成前に永続化する関数
        def select(nid, items, recommended):
            if nid=='__NONE__':
                st.info('訂正する記事を選んでください。')
                return
            d['news'] = next(n for n in items if n['news_id']==nid)
            store.save_learning_draft(run['experiment_id'],item,d)
            st.rerun()
        render_news_list(articles,result['recommended_news'],select,key_prefix=prefix)
        return
    render_article(d['news'])
    if not d.get('prediction'):
        if st.button('分身AIの意見を生成する',type='primary',key=prefix+'generate'):
            if 'candidates' not in d:
                d['candidates'] = generate_opinion_candidates(d['news'])
                item = store.save_learning_draft(run['experiment_id'],item,d)
            d['prediction'] = predict_user_opinion(run['user_id'],d['news'],d['candidates'])
            store.save_learning_draft(run['experiment_id'],item,d)
            st.rerun()
        return
    st.info('分身AIの意見：'+d['prediction']['predicted_opinion_text'])
    if 'response' not in d:
        selected = render_opinion_selector(d['candidates'],prefix+'opinion',developer=False)
        extra = st.text_area('補足・訂正（該当する意見がない場合は必須）',key=prefix+'extra')
        if st.button('この意見で進む',type='primary',key=prefix+'answer'):
            if not selected or (selected=='none' and not extra.strip()):
                st.warning('意見を選択し、該当しない場合は意見を入力してください。')
                return
            opts = opinion_options(d['candidates'])
            d['response'] = {'selected_opinion_id':selected,'selected_opinion_text':opts.get(selected,''),'correction_text':extra.strip()}
            store.save_learning_draft(run['experiment_id'],item,d)
            st.rerun()
        return
    if 'review' not in d:
        if st.button('確認用の意見を整理する',key=prefix+'review',type='primary'):
            d['review'] = generate_review(d['news'],**d['response'],prediction=d['prediction'],opinion_candidates=d['candidates'],speech_style_id=get_speech_style(run['user_id'])['preset_id'])
            store.save_learning_draft(run['experiment_id'],item,d)
            st.rerun()
        return
    st.subheader('STEP 2｜あなたの意見を確認')
    render_opinion_editor(prefix,d['review']['user_opinion'],False)
    render_reason_input(prefix,False)
    st.subheader('STEP 3｜AIが推測したあなたの価値観・判断傾向')
    feedback = []
    for index, text in enumerate(d['prediction'].get('inferred_tendencies',[]),1):
        with st.container(border=True):
            st.caption(f'判断傾向 {index}')
            st.write(str(text))
            rating = render_rating(prefix+f'rating_{index}')
            correction = st.text_area('どこが違うか、あなたの考えを教えてください',key=prefix+f'feedback_{index}')
            feedback.append({'hypothesis_index':index,'ai_hypothesis':str(text),'user_rating':rating,'user_correction':correction.strip() if rating in ('一部合っている','違う') else ''})
    added = st.text_area('その他の価値観・判断傾向（任意）',key=prefix+'added')
    if st.button('訂正と評価を保存して次へ',type='primary',key=prefix+'save'):
        from value_feedback import validate_value_feedback
        validate_value_feedback(feedback)
        # 選択肢は理由文と区別し、短い本人記述だけを理由として保存する。
        final = st.session_state['review_user_opinion_'+prefix]
        reason = st.session_state.get('participant_reason_text_'+prefix,'').strip()
        store.finish_learning(run,item,final,reason,feedback,added.strip(),
                              reason_category=st.session_state.get('participant_reason_category_'+prefix))
        st.rerun()


# 保存済みの個別評価を日本語の項目と全文で表示する関数
def render_result_detail(row):
    d = row['data']
    fields = [('評価時点',row['checkpoint']),('状態','確定済み' if row['completed'] else '未完了')]
    if row['evaluation_type']=='news':
        fields += [('ニュース',d.get('news',{}).get('title',''))]
        actual = d.get('actual',{})
        prediction = d.get('prediction',{})
        fields += [('本人の回答',actual.get('opinion_text','')),('本人の判断理由',actual.get('reason','')),
                   ('分身AIの予測',prediction.get('predicted_opinion_text','')),('予測理由',prediction.get('prediction_reason',''))]
        if 'reason_score' in d: fields.append(('判断理由の一致度',d['reason_score'] if d['reason_score'] is not None else '評価不可'))
        fields.append(('評価コメント',d.get('comment','')))
    else:
        fields.append(('テーマ',d.get('theme','')))
        for message in d.get('messages',[]):
            turn = str(message['turn'])
            fields.append((turn+'番目：'+('本人の分身AI' if message['role']=='self' else '相手AI'),message['content']))
            rating = d.get('ratings',{}).get(turn,{})
            for key,label in (('conclusion','結論の一致'),('reason','判断理由の一致'),('likeness','発言の本人らしさ'),('comment','評価コメント')):
                if key in rating: fields.append((turn+'番目 '+label,rating[key] if rating[key] is not None else '評価不可'))
    st.table([{'項目':k,'保存内容':str(v)} for k,v in fields])


# 評価結果を概要と比較表と個別詳細に整理する関数
def render_results(store, run, state, rows):
    runs = store.runs(run['user_id'])
    options = {str(r['experiment_id']):r for r in runs}
    selected = st.selectbox('結果を確認する実験',list(options),index=list(options).index(str(run['experiment_id'])),format_func=lambda k:options[k]['name'],key='experiment_result_run_'+run['user_id'])
    shown = options[selected]
    if selected != str(run['experiment_id']):
        state, rows = store.state(selected)
    st.subheader('実験概要')
    st.write('参加者ID：'+shown['user_id'])
    st.write('状態：'+('完了' if state['phase']=='complete' else '進行中'))
    if selected != str(run['experiment_id']):
        st.caption('旧方式の実験記録（閲覧のみ）。保存内容は変更していません。')
    else:
        st.write('現在の段階：'+state['point']+('開始待ち' if state['phase']=='ready' else '完了' if state['phase']=='complete' else '評価'))
        st.caption('通常モードでの学習量・次の評価開始時期は研究者が決めます。')
    st.write(f"評価完了：{sum(bool(r['completed']) for r in rows)} / 32件")
    from experiment_results import comparison_rows, evaluation_rows, render_learning_comparison, render_imports, render_usage
    checkpoints=store.checkpoints(selected)
    summary = comparison_rows(rows,checkpoints)
    render_usage(store.usage(shown['user_id']))
    render_learning_comparison(summary,store,shown,checkpoints)
    from access_control import is_admin
    if is_admin():
        render_imports(store,shown)
    st.subheader('T0〜T3の評価結果比較')
    for kind in ('ニュース',*THEMES.values()):
        entries = [r for r in summary if r['種類']==kind]
        if not any(any(r[k+'_n'] for k in ('match','reason','conclusion','likeness')) for r in entries):
            st.caption(kind+'：未評価')
            continue
        st.write('**'+kind+'**')
        names = {'match':'意見一致率','reason':'判断理由の一致度','conclusion':'結論の一致','likeness':'発言の本人らしさ'}
        keys = ('match','reason') if kind=='ニュース' else ('conclusion','reason','likeness')
        table = [{'評価時点':r['時点'],**{names[k]:r[k] if r[k] is not None else '未評価' for k in keys},**{names[k]+'の評価件数':r[k+'_n'] for k in keys}} for r in entries]
        for entry,source in zip(table,entries):
            entry.update({label:source.get(key,'不明') for key,label in (('evaluation_started_at','評価開始日時'),('news_usage','ニュース利用回数'),('dialogue_usage','対話利用回数'),('dialogue_corrections','対話訂正数'),('imported_evaluations','取り込み件数'))})
        st.dataframe(table,hide_index=True,width='stretch')
        if kind=='ニュース':
            for key in keys:
                frame = pd.DataFrame({'評価時点':[r['時点'] for r in entries],names[key]:[r[key] for r in entries]}).set_index('評価時点')
                st.line_chart(frame)
        else:
            frame = pd.DataFrame([{'評価時点':r['時点'],**{names[k]:r[k] for k in keys}} for r in entries]).set_index('評価時点')
            st.line_chart(frame)
    a,b = st.columns(2)
    point = a.selectbox('評価時点で絞り込み',['すべて',*CHECKPOINTS],key='experiment_result_point')
    kind = b.selectbox('評価の種類',['すべて','ニュース','対話'],key='experiment_result_kind')
    selected_rows = [r for r in rows if (point=='すべて' or r['checkpoint']==point) and (kind=='すべて' or r['evaluation_type']==('news' if kind=='ニュース' else 'dialogue'))]
    st.download_button('評価データをCSV出力',csv_bytes(evaluation_rows(selected_rows,checkpoints)),'experiment-evaluations.csv','text/csv',key='experiment_data_csv')
    st.caption('個別CSVは上の絞り込みに対応します。比較CSVは選択した実験の確定済み評価を集計します。')
    st.download_button('比較結果をCSV出力',csv_bytes(summary),'experiment-comparison.csv','text/csv',key='experiment_summary_csv')
    st.subheader('個別の評価結果')
    filter_key = (selected,point,kind)
    if st.session_state.get('experiment_details_filter') != filter_key:
        st.session_state.experiment_details_filter = filter_key
        st.session_state.experiment_details_page = 1
    page = st.session_state.get('experiment_details_page',1)
    for row in selected_rows[(page-1)*10:page*10]:
        title = row['data'].get('theme') or row['data'].get('news',{}).get('title','')
        with st.expander(row['checkpoint']+'｜'+title+'｜'+('確定済み' if row['completed'] else '未完了')):
            render_result_detail(row)
    a,b = st.columns(2)
    if a.button('前へ',disabled=page<=1,key='experiment_details_prev'):
        st.session_state.experiment_details_page=page-1
        st.rerun()
    if b.button('次へ',disabled=page*10>=len(selected_rows),key='experiment_details_next'):
        st.session_state.experiment_details_page=page+1
        st.rerun()
