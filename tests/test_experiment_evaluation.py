"""評価専用の進行・本人情報の分離・比較とCSVの互換性を検証する。"""
import csv
import io
import unittest
from unittest.mock import MagicMock,patch
from streamlit.testing.v1 import AppTest
from experiment_evaluation import evaluation_state, participant_payload, EvaluationExperimentStore
from experiment_results import comparison_rows,evaluation_rows
from research_data import csv_bytes
from test_experiment_ui import SCRIPT


class EvaluationOnlyTests(unittest.TestCase):
    # 完了済みの1時点分の枠を構築する関数
    def completed(self,point):
        return [dict(checkpoint=point,evaluation_type=k,slot=i,completed=True) for k,n in (('news',5),('dialogue',3)) for i in range(1,n+1)]

    # 訂正回数なしで順序と明示開始待ちを維持することを検証する関数
    def test_order_manual_start_and_completion(self):
        rows=[];points=[]
        for p in ('T0','T1','T2','T3'):
            self.assertEqual(evaluation_state(rows,points)['phase'],'ready')
            self.assertEqual(evaluation_state(rows,points)['point'],p)
            points.append({'checkpoint':p})
            self.assertEqual(evaluation_state(rows,points)['phase'],'evaluation')
            partial=self.completed(p)[:-1]
            self.assertEqual(evaluation_state(rows+partial,points)['point'],p)
            rows+=self.completed(p)
        self.assertEqual(evaluation_state(rows,points)['phase'],'complete')

    # 重複と未確定の枠を進行に加算しないことを検証する関数
    def test_duplicate_and_incomplete(self):
        row=self.completed('T0')[0]
        state=evaluation_state([row,row,dict(row,slot=2,completed=False)],[{'checkpoint':'T0'}])
        self.assertEqual(state['news'],1)

    # 選択済みと本人入力だけを学習原文に含めることを検証する関数
    def test_person_only_payload_and_legacy_compatibility(self):
        data={'actual':{'opinion_id':'2','opinion_text':'本人の意見','reason':'DO_NOT_USE_COMBINED',
            'reason_candidates':['理由A','UNSELECTED'],'selected_reasons':['理由A'],
            'free_reason':'自由理由','other_selected':True,'other_reason':'補足'},
            'prediction':{'prediction_reason':'AI_REASON'},'reason_score':5}
        payload=participant_payload(data)
        self.assertEqual(payload['reason'],'理由A\n自由理由\n補足')
        self.assertNotIn('UNSELECTED',str(payload));self.assertNotIn('AI_REASON',str(payload))
        self.assertEqual(participant_payload({'actual':{'opinion_text':'旧本人意見','reason':'旧本人理由'}})['reason'],'旧本人理由')
        with self.assertRaises(ValueError):participant_payload({'prediction':{'predicted_opinion_text':'AI'}})

    # 旧情報が不明となり既存の評価原本列と比較列が残ることを検証する関数
    def test_csv_snapshot_columns_and_unknown(self):
        rows=[{'checkpoint':'T0','evaluation_type':'news','slot':1,'completed':False,'data':{'actual':{'opinion_text':'全文','reason':'理由'}},'snapshot':{'old':'original'}}]
        checkpoints=[{'checkpoint':'T0','snapshot':{'evaluation_started_at':'2026-12-01T00:00:00Z','news_usage':3,'dialogue_usage':None,'imported_evaluations':0}}]
        values=evaluation_rows(rows,checkpoints)
        self.assertEqual(values[0]['data'],rows[0]['data']);self.assertEqual(values[0]['snapshot'],rows[0]['snapshot'])
        self.assertEqual(values[0]['news_usage'],3);self.assertEqual(values[0]['dialogue_usage'],'不明')
        exported=list(csv.DictReader(io.StringIO(csv_bytes(values).decode('utf-8-sig'))))[0]
        self.assertEqual(exported['news_usage'],'3');self.assertEqual(exported['dialogue_usage'],'不明')
        self.assertEqual(exported['participant_opinion'],'全文')
        summary=comparison_rows([],checkpoints)
        self.assertEqual(len(summary),16)
        self.assertTrue(all(r['match'] is None and r['match_n']==0 for r in summary))
        self.assertTrue(all(r['news_usage']=='不明' for r in summary if r['時点']!='T0'))
        self.assertEqual(next(r for r in summary if r['時点']=='T0')['imported_evaluations'],0)

    # 管理者の確認前に接続せず旧学習APIを拒否することを検証する関数
    def test_admin_import_guard_and_removed_learning(self):
        backend=MagicMock();store=EvaluationExperimentStore(backend,user_id='P1')
        with patch('experiment_evaluation.require_admin',side_effect=PermissionError):
            for action in (lambda:store.import_preview('e',['T0']),lambda:store.import_evaluations('e',['T0'],[]),lambda:store.retry_import_jobs('e',['T0'])):
                with self.assertRaises(PermissionError):action()
        backend.connection.assert_not_called()
        with self.assertRaises(ValueError):store.learning_step('e')
        with self.assertRaises(ValueError):store.finish_learning()

    # 次時点の開始操作が表示され学習画面が出ないことを検証する関数
    def test_ready_ui_explicit_start(self):
        script=SCRIPT.replace("store.state.side_effect=lambda e:","store.start_checkpoint.side_effect=lambda e,p: st.session_state.update(start_clicked=p)\nstore.state.side_effect=lambda e:")
        script=script.replace("__import__('experiment_evaluation').evaluation_state(list(st.session_state.saved_items.values()),store.checkpoints.return_value)","dict(phase='ready',point='T1',news=0,dialogue=0,target=0,corrections=None)")
        app=AppTest.from_string(script,default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertIn('T1の評価を開始',[b.label for b in app.button])
        self.assertNotIn('本人回答を確定',[b.label for b in app.button])
        next(b for b in app.button if b.label=='T1の評価を開始').click().run()
        self.assertEqual(app.session_state['start_clicked'],'T1')

    # ニュース訂正の保存済み件数とゼロ件を利用状況に表示することを検証する関数
    def test_news_correction_usage_metric(self):
        for count in (0,7):
            app=AppTest.from_string("from experiment_results import render_usage\nrender_usage({'news_corrections':"+str(count)+"})").run()
            self.assertFalse(app.exception)
            metric=next(m for m in app.metric if m.label=='ニュース意見訂正数')
            self.assertEqual(metric.value,str(count))

    # 保存済み利用件数を指定名称で表示することを検証する関数
    def test_completed_usage_labels(self):
        app=AppTest.from_string("from experiment_results import render_usage\nrender_usage({'news_usage':8,'dialogue_usage':3})").run()
        metrics={m.label:m.value for m in app.metric}
        self.assertEqual(metrics['ニュース推薦モード利用回数'],'8')
        self.assertEqual(metrics['対話モード利用回数'],'3')
