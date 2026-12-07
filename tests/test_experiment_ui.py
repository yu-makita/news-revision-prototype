import unittest
from streamlit.testing.v1 import AppTest


SCRIPT = """
import streamlit as st
from unittest.mock import MagicMock,patch
from copy import deepcopy
from experiment_protocol import validate_item
from pages.experiment_page import show_experiment_page
from test_opinion_structure import axis_data
st.session_state.setdefault('_admin_authenticated',True)
for key in list(st.session_state):
    if key.startswith('experiment_') and not isinstance(st.session_state[key],bool):st.session_state[key]=st.session_state[key]
st.session_state.setdefault('saved_items',{})
eid='11111111-1111-1111-1111-111111111111'
run=dict(experiment_id=eid,name='UI実験',user_id='P1',baseline_corrections=0,conditions={'evaluation_protocol':'pilot-evaluation-v3'})
if not st.session_state.get('initialized'):
    st.session_state.initialized=True
    st.session_state.saved_items[('news',1)]={'data':{'news':{'news_id':'n','title':'ニュース全文','summary':'概要'},'candidates':axis_data(),'conditions':{'learning':False}},'checkpoint':'T0','slot':1,'revision':1,'completed':False,'evaluation_type':'news'}
store=MagicMock()
store.ready.return_value=True
store.ensure_run.return_value=run
store.participants.return_value=[{'user_id':'P1','display_name':'本人'}]
store.runs.return_value=[run]
store.pending_learning.return_value=0
store.usage.return_value={}
store.checkpoints.return_value=[{'checkpoint':'T0','snapshot':{}}]
store.import_preview.return_value=[]
store.activity_after.return_value=[]
store.state.side_effect=lambda e: (__import__('experiment_evaluation').evaluation_state(list(st.session_state.saved_items.values()),store.checkpoints.return_value),list(st.session_state.saved_items.values()))
store.item.side_effect=lambda e,p,k,s:deepcopy(st.session_state.saved_items.get((k,s)))
store.news.return_value=[dict(news_id='n2',title='別の記事',summary='概要',ai_summary='概要')]
def save(e,p,k,s,data,previous=None,completed=False):
    validate_item(k,s,data,completed)
    item=dict(data=deepcopy(data),checkpoint=p,slot=s,revision=(previous or {}).get('revision',0)+1,completed=completed,evaluation_type=k)
    st.session_state.saved_items[(k,s)]=item
    return item
store.save.side_effect=save
with patch('experiment_evaluation.EvaluationExperimentStore',return_value=store),patch('pages.experiment_page.ExperimentStore',return_value=store):
    show_experiment_page()
"""


class ExperimentUITests(unittest.TestCase):
    # 保存境界を置換して自動進行画面を表示する関数
    def app(self):
        return AppTest.from_string(SCRIPT,default_timeout=30).run()

    # 手動登録を廃止し本人回答を予測前に確定することを検証する関数
    def test_automatic_t0_and_blind_answer(self):
        app=self.app()
        self.assertFalse(app.exception)
        self.assertEqual([tab.label for tab in app.tabs],['実験を進める','結果・CSV'])
        self.assertFalse(any(w.label in ('実験名','評価時点','作業する実験','作業する評価時点') for w in [*app.text_input,*app.selectbox]))
        self.assertFalse(any(b.label=='AIの予測を生成・表示' for b in app.button))
        next(b for b in app.button if b.label=='この意見を選ぶ').click().run()
        next(w for w in app.text_area if w.label=='あなたの判断理由（任意）').set_value('本人の理由全文').run()
        next(b for b in app.button if b.label=='本人回答を確定').click().run()
        self.assertFalse(app.exception)
        self.assertIn('AIの予測を生成・表示',[b.label for b in app.button])
        self.assertEqual(app.session_state['saved_items'][('news',1)]['data']['actual']['reason'],'本人の理由全文')

    # 確定評価の次のニュースと二種類のCSVが表示されることを検証する関数
    def test_resume_next_news_and_two_csv_buttons(self):
        app=self.app()
        items=dict(app.session_state['saved_items'])
        items[('news',1)]['completed']=True
        items[('news',1)]['data'].update(actual={'opinion_id':'3'},prediction={'predicted_opinion_id':'4'},reason_score=4)
        app.session_state.saved_items=items
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(any('ニュース評価 2 / 5' in w.value for w in app.subheader))
        self.assertEqual(len(app.get('download_button')),2)
        self.assertTrue(any('#FFFBE6' in w.value for w in app.markdown))
        self.assertFalse(any('作業する' in w.label for w in app.selectbox))

    # 本人ログインだけで開始でき他人の状態を使わないことを検証する関数
    def test_participant_entry_and_pause(self):
        script=SCRIPT.replace("st.session_state.setdefault('_admin_authenticated',True)","st.session_state.update(user_id='P1',_authenticated_user_id='P1')")
        app=AppTest.from_string(script,default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertFalse(any(w.label=='実験対象の参加者' for w in app.selectbox))
        self.assertTrue(any(b.label=='本人回答を確定' for b in app.button))
        # This isolated script deliberately always renders the page; inspect the navigation state.
        next(b for b in app.button if b.label=='通常モードへ戻る（実験を一時中断）').click().run()
        self.assertIsNone(app.session_state['app_mode'])
        self.assertTrue(app.session_state['saved_items'])

    # 未準備DBでは自動作成せずマイグレーション案内だけを表示する関数
    def test_unprepared_database(self):
        app=AppTest.from_string(SCRIPT.replace('store.ready.return_value=True','store.ready.return_value=False')).run()
        self.assertFalse(app.exception)
        self.assertTrue(any('009' in w.value for w in app.info))
        self.assertFalse(app.tabs)

    # 未認証では保存先を取得しないことを検証する関数
    def test_unauthenticated_denied(self):
        app=AppTest.from_string("""
import streamlit as st
from unittest.mock import patch
from pages.experiment_page import show_experiment_page
with patch('pages.experiment_page.ExperimentStore') as store:
    try: show_experiment_page()
    except PermissionError: st.write('アクセス拒否')
    st.session_state.connected=store.called
""").run()
        self.assertFalse(app.session_state['connected'])
        self.assertFalse(app.tabs)


if __name__=='__main__':unittest.main()
