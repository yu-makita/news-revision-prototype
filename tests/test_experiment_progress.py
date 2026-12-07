"""自動進行・本人境界・再開時入力の回帰検証。"""
import copy
import unittest
from unittest.mock import MagicMock, patch
from experiment_progress import progress_state, AutomaticExperimentStore
from experiment_protocol import generate_dialogue, prepare_dialogue, FIXED_OPPONENT, aggregate


class ProgressTests(unittest.TestCase):
    # 一つの時点の全確定枠を生成する関数
    def completed(self, point):
        return [dict(checkpoint=point,evaluation_type=kind,slot=i,completed=True) for kind,size in (('news',5),('dialogue',3)) for i in range(1,size+1)]

    # 0回から10回まで全段階と不完全評価を検証する関数
    def test_complete_protocol_and_partial_resume(self):
        rows=[]
        for point,count in (('T0',0),('T1',3),('T2',6),('T3',10)):
            state=progress_state(rows,count)
            self.assertEqual((state['phase'],state['point']),('evaluation',point))
            partial=self.completed(point)[:3]
            state=progress_state(rows+partial,count)
            self.assertEqual((state['news'],state['dialogue']),(3,0))
            rows += self.completed(point)
            state=progress_state(rows,count)
            self.assertEqual(state['phase'],'complete' if point=='T3' else 'learning')
        self.assertEqual(progress_state(rows,10)['corrections'],10)

    # 重複行や未確定評価を完了件数として数えないことを検証する関数
    def test_deduplicated_completion_and_missing_scores(self):
        row=dict(checkpoint='T0',evaluation_type='news',slot=1,completed=True)
        self.assertEqual(progress_state([row,row,dict(row,slot=2,completed=False)],0)['news'],1)
        values=aggregate([])
        self.assertTrue(all(r['reason'] is None and r['reason_n']==0 for r in values))

    # 本人ストアで他人のIDを接続前に拒否することを検証する関数
    def test_owner_scope_rejected_before_connection(self):
        backend=MagicMock()
        store=AutomaticExperimentStore(backend,user_id='P1')
        with patch('experiment_store.require_owner'):
            for action in (lambda:store.ensure_run('P2'),lambda:store.runs('P2'),lambda:store.news('P2'),lambda:store.results(uid='P2')):
                with self.assertRaises(PermissionError):action()
        backend.connection.assert_not_called()

    # 保存済みペルソナがあればRAGを再取得せず残りの発言を生成することを検証する関数
    def test_snapshot_resume_without_rag_and_fixed_polite_opponent(self):
        backend=MagicMock()
        backend.connection.return_value.__enter__.return_value.info.transaction_status=0
        data={'theme':'テーマ','theme_kind':'baseball','news':{},'opponent':FIXED_OPPONENT,'opponent_version':'exchange-v1',
              'conditions':{'learning':False},'persona_snapshot':{'profile':{}},'speech_style_id':'frank',
              'messages':[{'turn':1,'role':'opponent','speaker_id':'EVAL_OPPONENT','content':'保存済み'}]}
        item=dict(data=data,checkpoint='T0',slot=1,revision=1)
        store=MagicMock()
        store.save.side_effect=lambda e,p,k,s,d,prev:dict(prev,data=copy.deepcopy(d))
        with patch('database.get_spreadsheet',return_value=backend),patch('dialogue_data_interface.fetch_dialogue_persona',side_effect=AssertionError('RAG must not be used')),patch('dialogue_generator.generate_dialogue_turn',return_value={'content':'発言'}) as generate:
            result=generate_dialogue(store,{'user_id':'P1','experiment_id':'r'},item)
        self.assertEqual(generate.call_count,5)
        self.assertEqual([c.kwargs['speech_style_id'] for c in generate.call_args_list],['frank','polite','frank','polite','frank'])
        self.assertEqual(len(result['data']['messages']),6)
        self.assertEqual(result['data']['messages'][0]['content'],'保存済み')

    # 新しい評価では入力された相手ペルソナを使わないことを検証する関数
    def test_opponent_is_fixed_at_preparation(self):
        store=MagicMock()
        prepare_dialogue(store,{'experiment_id':'r'},'T0',1,'野球','自由な別ペルソナ')
        data=store.save.call_args.args[4]
        self.assertEqual(data['opponent'],FIXED_OPPONENT)
        self.assertEqual(data['opponent_version'],'exchange-v1')


if __name__=='__main__':unittest.main()
