import unittest
from streamlit.testing.v1 import AppTest


SCRIPT = '''
import streamlit as st
from unittest.mock import MagicMock,patch
from copy import deepcopy
from datetime import datetime,timezone
from experiment_protocol import validate_item
from pages.experiment_page import show_experiment_page
from test_opinion_structure import axis_data
st.session_state.setdefault('_admin_authenticated',True)
for key in list(st.session_state):
    if key.startswith('experiment_') and not isinstance(st.session_state[key],bool):st.session_state[key]=st.session_state[key]
st.session_state.setdefault('saved_items',{})
eid='11111111-1111-1111-1111-111111111111'
run=dict(experiment_id=eid,name='UI実験',user_id='P1',baseline_corrections=0)
if not st.session_state.saved_items:
    st.session_state.saved_items[('news',1)]={'data':{'news':{'news_id':'n','title':'ニュース全文','summary':'概要'},'candidates':axis_data(),'conditions':{'learning':False}},'checkpoint':'T0','slot':1,'revision':1,'completed':False}
    st.session_state.saved_items[('dialogue',1)]={'data':{'theme_kind':'baseball','theme':'野球','news':{},'conditions':{'learning':False},'opponent':'質問者','messages':[{'turn':i,'role':'self' if i%2==0 else 'opponent','speaker_id':'P1' if i%2==0 else 'EVAL_OPPONENT','content':'保存した発言全文'} for i in range(1,7)]},'checkpoint':'T0','slot':1,'revision':1,'completed':False}
store=MagicMock()
store.ready.return_value=True
store.participants.return_value=[{'user_id':'P1','display_name':'本人'},{'user_id':'P2','display_name':'相手'}]
store.counts.return_value=dict(answers=2,feedback=3,rag_memories=1,count_source='manual',count_condition='手動集計')
store.runs.return_value=[run]
store.checkpoints.return_value=[dict(checkpoint='T0',correction_count=0)]
store.item.side_effect=lambda e,p,k,s:deepcopy(st.session_state.saved_items.get((k,s)))
store.news.return_value=[dict(news_id='n2',title='別の記事',summary='概要',ai_summary='概要')]
store.results.return_value=([],0)
store.aggregates.return_value=[]
def save(e,p,k,s,data,previous=None,completed=False):
    validate_item(k,s,data,completed)
    item=dict(data=deepcopy(data),checkpoint=p,slot=s,revision=(previous or {}).get('revision',0)+1,completed=completed)
    st.session_state.saved_items[(k,s)]=item
    return item
store.save.side_effect=save
with patch('pages.experiment_page.ExperimentStore',return_value=store):
    show_experiment_page()
'''


class ExperimentUITests(unittest.TestCase):
    def app(self):
        return AppTest.from_string(SCRIPT,default_timeout=30).run()

    def test_admin_four_sections_blind_answer_and_draft_navigation(self):
        app=self.app(); self.assertFalse(app.exception)
        self.assertEqual([tab.label for tab in app.tabs],['設定・開始','ニュース評価','対話評価','結果・CSV'])
        self.assertFalse(app.radio[0].value)
        self.assertNotIn('AIの予測を生成・表示',[b.label for b in app.button])
        answer=next(w for w in app.text_area if w.label=='あなたの判断理由')
        answer.set_value('本人の理由全文').run()
        # Change slot and return; prefixed draft widget state must remain.
        slot=next(w for w in app.selectbox if w.label=='評価ニュース')
        slot.select(2).run();next(w for w in app.selectbox if w.label=='評価ニュース').select(1).run()
        self.assertEqual(next(w for w in app.text_area if w.label=='あなたの判断理由').value,'本人の理由全文')
        app.radio[0].set_value('3').run()
        next(b for b in app.button if b.label=='本人回答を確定').click().run()
        self.assertFalse(app.exception)
        self.assertIn('AIの予測を生成・表示',[b.label for b in app.button])
        self.assertEqual(app.session_state['saved_items'][('news',1)]['data']['actual']['opinion_id'],'3')

    def test_rating_not_implicitly_finalized_and_three_independent_scores(self):
        app=self.app()
        next(b for b in app.button if b.label=='対話評価を保存').click().run()
        self.assertTrue(any('未評価' in w.value for w in app.warning))
        self.assertFalse(app.session_state['saved_items'][('dialogue',1)]['completed'])
        for widget in list(app.selectbox):
            if widget.label in ('結論の一致','判断理由の一致','発言の本人らしさ'):
                widget.select('評価不可')
        app.run()
        next(b for b in app.button if b.label=='対話評価を保存').click().run()
        self.assertFalse(app.exception)
        item=app.session_state['saved_items'][('dialogue',1)]
        self.assertTrue(item['completed'])
        self.assertEqual(set(item['data']['ratings']),{'2','4','6'})
        self.assertTrue(all(r['reason'] is None for r in item['data']['ratings'].values()))

    def test_unprepared_database_shows_migration_guidance_without_normal_saves(self):
        app=AppTest.from_string('''
import streamlit as st
from unittest.mock import patch
from pages.experiment_page import show_experiment_page
st.session_state._admin_authenticated=True
with patch('pages.experiment_page.ExperimentStore') as store:
    store.return_value.ready.return_value=False
    show_experiment_page()
    st.session_state.calls=store.return_value.method_calls
''').run()
        self.assertFalse(app.exception)
        self.assertIn('007',app.info[0].value)
        self.assertEqual(len(app.session_state['calls']),1)

    def test_admin_navigation_logout_and_participant_denial(self):
        script = '''
import streamlit as st
from unittest.mock import patch
from participant_auth import render_admin_access
from pages.experiment_page import show_experiment_page
if not st.session_state.get('initialized'):
    st.session_state._admin_authenticated=True
    st.session_state.initialized=True
st.session_state.setdefault('admin_console',True)
st.session_state.setdefault('draft_answer','既存の未確定回答')
render_admin_access()
if st.session_state.get('admin_experiment'):
    with patch('pages.experiment_page.ExperimentStore') as store:
        store.return_value.ready.return_value=False
        show_experiment_page()
'''
        app=AppTest.from_string(script).run()
        next(b for b in app.button if b.label=='実験モード').click().run()
        self.assertTrue(app.info)
        self.assertEqual(app.session_state['draft_answer'],'既存の未確定回答')
        self.assertFalse(app.radio)  # No participant display-mode selector.
        next(b for b in app.button if b.label=='管理者ログアウト').click().run()
        self.assertFalse(app.session_state.get('admin_experiment'))
        self.assertNotIn('実験モード',[b.label for b in app.button])
        denied=AppTest.from_string('''
import streamlit as st
from unittest.mock import patch
from pages.experiment_page import show_experiment_page
st.session_state.update(user_id='P1',_authenticated_user_id='P1')
with patch('pages.experiment_page.ExperimentStore') as store:
    try:show_experiment_page()
    except PermissionError:st.write('アクセス拒否')
    st.session_state.connected=store.called
''').run()
        self.assertFalse(denied.session_state['connected'])
        self.assertFalse(denied.tabs)


if __name__=='__main__':unittest.main()
