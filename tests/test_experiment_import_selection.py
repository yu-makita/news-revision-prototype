"""ニュース回答の個別選択・状態分類・管理者専用画面を検証する。"""
from copy import deepcopy
from datetime import datetime,timezone
import unittest
from streamlit.testing.v1 import AppTest
from experiment_results import import_status,import_groups,checked_evaluations


class ImportSelectionTests(unittest.TestCase):
    # 同じ参加者の5つの確定ニュース回答を作成する関数
    def rows(self):
        return [dict(evaluation_id=str(i),checkpoint='T0',slot=i,completed=True,imported_at=None,synced_at=None,
            sync_status=None,progress=None,data={'news':{'title':'記事'+str(i)},'actual':{'opinion_text':'本人意見'}},
            payload={'opinion_text':'本人意見'+str(i),'reason':'本人理由'+str(i)}) for i in range(1,6)]

    # 任意3件だけをチェックし不正な評価IDは採用しないことを検証する関数
    def test_three_of_five_and_uncheck(self):
        rows=self.rows()
        edited=[{'評価ID':str(i),'選択':i in (1,3,5)} for i in range(1,6)]
        self.assertEqual(checked_evaluations(rows,edited),['1','3','5'])
        self.assertEqual(checked_evaluations(rows,[{'評価ID':'outside','選択':True}]),[])
        self.assertEqual(checked_evaluations(rows,[{'評価ID':str(i),'選択':False} for i in range(1,6)]),[])

    # 同期中と失敗は選択不可で完了済みだけを履歴に移すことを検証する関数
    def test_pending_failure_and_complete_groups(self):
        rows=self.rows()
        for index,status in enumerate(('pending','running','retry','succeeded')):
            rows[index].update(imported_at='saved',sync_status=status)
        pending,processing,done=import_groups(rows)
        self.assertEqual([r['evaluation_id'] for r in pending],['5'])
        self.assertEqual(len(processing),3);self.assertEqual(len(done),1)
        self.assertEqual(checked_evaluations(rows,[{'評価ID':str(i),'選択':True} for i in range(1,6)]),['5'])
        self.assertIn('同期失敗',import_status(rows[2]))
        self.assertEqual(import_status(dict(rows[0],synced_at='finished')),'同期完了')

    # 一覧の全選択と解除および完了履歴の読み取り専用表示を検証する関数
    def test_ui_select_all_clear_and_history(self):
        script="""
import streamlit as st
from unittest.mock import MagicMock,patch
from experiment_results import render_imports
st.session_state._admin_authenticated=True
store=MagicMock()
rows=ROWS
store.import_preview.return_value=rows
render_imports(store,{'experiment_id':'e','user_id':'P1','name':'実験'})
""".replace('rows=ROWS','rows='+repr(self.rows()))
        app=AppTest.from_string(script,default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertIn('未取り込みのニュース回答',[s.value for s in app.subheader])
        next(b for b in app.button if b.label=='すべて選択').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.session_state['experiment_import_e_selection']),5)
        next(b for b in app.button if b.label=='選択解除').click().run()
        self.assertEqual(app.session_state['experiment_import_e_selection'],[])
        self.assertTrue(next(b for b in app.button if b.label=='選択したニュース回答を一括取り込み').disabled)
        self.assertIn('取り込み済み履歴',[s.value for s in app.subheader])

    # 完了したニュースを候補から除外して履歴と元回答を確認できることを検証する関数
    def test_ui_completed_history_readonly(self):
        rows=self.rows()
        for r in rows[:3]:
            r.update(imported_at='2026-12-01T00:00:00+00:00',synced_at='2026-12-01T00:01:00+00:00',sync_status='succeeded')
        script="""
import streamlit as st
from unittest.mock import MagicMock
from experiment_results import render_imports
st.session_state._admin_authenticated=True
store=MagicMock()
store.import_preview.return_value=ROWS
render_imports(store,{'experiment_id':'e','user_id':'P1','name':'実験'})
""".replace('ROWS',repr(rows))
        app=AppTest.from_string(script,default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.selectbox[0].options),3)
        self.assertTrue(any('RAG同期完了日時' in frame.value.columns for frame in app.dataframe))
        next(b for b in app.button if b.label=='すべて選択').click().run()
        self.assertEqual(set(app.session_state['experiment_import_e_selection']),{'4','5'})
