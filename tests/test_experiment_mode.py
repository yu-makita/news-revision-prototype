import copy
from contextlib import contextmanager
import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

from evaluation_context import evaluation_run, assert_learning_allowed, _evaluating
from experiment_store import ExperimentStore
from experiment_protocol import validate_item, aggregate, news_metrics, predict_news, generate_dialogue
from test_opinion_structure import axis_data, fallback_data


def news_data():
    return {'news':{'news_id':'n1','title':'記事','summary':'概要'},'candidates':axis_data(),
            'conditions':{'learning':False},'actual':{'opinion_id':'3','opinion_text':'主軸の意見3',
            'reason':'ANSWER_MUST_NOT_LEAK'},'prediction':{'predicted_opinion_id':'4',
            'predicted_opinion_text':'主軸の意見4','prediction_reason':'予測理由'},'reason_score':4}


class ExperimentTests(unittest.TestCase):
    def test_nonadmin_denied_before_connection(self):
        backend=MagicMock(); store=ExperimentStore(backend)
        with patch('access_control.in_web_session',return_value=True), patch('access_control.is_admin',return_value=False):
            for fn in [store.ready,store.participants,lambda:store.counts('P1'),lambda:store.runs(),
                       lambda:store.results(),lambda:store.aggregates('x'),
                       lambda:store.save('x','T0','news',1,news_data())]:
                with self.assertRaises(PermissionError): fn()
        backend.connection.assert_not_called()

    def test_boundary_read_only_and_reset_after_failure(self):
        backend=MagicMock(); conn=backend.connection.return_value.__enter__.return_value
        conn.info.transaction_status=0
        with self.assertRaisesRegex(RuntimeError,'injected'):
            with evaluation_run('P1',backend):
                conn.execute.assert_called_with('SET TRANSACTION READ ONLY')
                with self.assertRaises(PermissionError): assert_learning_allowed()
                raise RuntimeError('injected')
        assert_learning_allowed()

    def test_existing_transaction_fails_closed(self):
        backend=MagicMock(); backend.connection.return_value.__enter__.return_value.info.transaction_status=2
        with self.assertRaises(RuntimeError):
            with evaluation_run('P1',backend): pass
        assert_learning_allowed()

    def test_all_write_boundaries_reject_before_external_calls(self):
        from postgres_storage import PostgresDatabase, database_write
        from pinecone_client import save_memory,update_memory,delete_memory
        from pgvector_memory import PgVectorMemoryStore
        from value_store import ValueStore
        from correction_jobs import CorrectionJobs
        backend=MagicMock(); postgres=PostgresDatabase(lambda:backend)
        vector=object.__new__(PgVectorMemoryStore)
        token=_evaluating.set(True)
        try:
            calls=[lambda:postgres.append('daily_news',{}),
                   lambda:postgres.save_basic_profile('P1',{}),
                   lambda:postgres.save_speech_style('P1','neutral'),
                   lambda:postgres.put_value('individual_values',{}),
                   lambda:save_memory('m','P1','correction','text'),
                   lambda:update_memory('m','P1','correction','text'),
                   lambda:delete_memory('P1','m'),
                   lambda:vector.save('m','P1','correction','text'),
                   lambda:vector.delete('P1','m'),
                   lambda:CorrectionJobs(postgres).enqueue('P1','revision','k'),
                   lambda:ValueStore(postgres).sync('P1'),
                   lambda:database_write(lambda: self.fail('write reached'))()]
            for call in calls:
                with self.assertRaises(PermissionError): call()
        finally: _evaluating.reset(token)
        backend.assert_not_called()

    def test_news_validation_matching_distance_legacy_and_no_implicit_rating(self):
        data=news_data(); validate_item('news',1,data,True)
        self.assertEqual(news_metrics(data),{'opinion_match':False,'axis_distance':1})
        data['candidates']=fallback_data(); self.assertIsNone(news_metrics(data)['axis_distance'])
        data.pop('actual')
        with self.assertRaises(ValueError):validate_item('news',1,data)
        data=news_data(); data.pop('reason_score')
        with self.assertRaises(ValueError):validate_item('news',1,data,True)

    def test_predict_receives_no_evaluation_answer_and_rag_remains_readable(self):
        data=news_data(); data.pop('prediction')
        item={'data':data,'checkpoint':'T0','slot':1}
        backend=MagicMock(); backend.connection.return_value.__enter__.return_value.info.transaction_status=0
        store=MagicMock()
        with patch('database.get_spreadsheet',return_value=backend), patch('opinion_generator.predict_user_opinion',return_value=news_data()['prediction']) as predict:
            predict_news(store,{'user_id':'P1','experiment_id':'run'},item)
        self.assertEqual(predict.call_args.args,('P1',data['news'],data['candidates']))
        self.assertNotIn('ANSWER_MUST_NOT_LEAK',str(predict.call_args))
        self.assertEqual(store.save.call_args.args[4]['actual']['reason'],'ANSWER_MUST_NOT_LEAK')

    def test_three_themes_six_turns_speaker_style_and_resume(self):
        backend=MagicMock(); backend.connection.return_value.__enter__.return_value.info.transaction_status=0
        for slot,theme in enumerate(('baseball','experience','random_news'),1):
            item={'data':{'theme_kind':theme,'theme':'テーマ','news':{},'conditions':{'learning':False},
                         'opponent':'質問する','messages':[]},'checkpoint':'T0','slot':slot,'revision':1}
            store=MagicMock()
            def save(*args,**kwargs):return dict(item,data=copy.deepcopy(args[4]))
            store.save.side_effect=save
            with patch('database.get_spreadsheet',return_value=backend), \
                 patch('dialogue_data_interface.fetch_dialogue_persona',return_value={'profile':{}}), \
                 patch('database.get_speech_style',return_value={'preset_id':'frank'}), \
                 patch('dialogue_generator.generate_dialogue_turn',return_value={'content':'生成全文'}) as gen:
                result=generate_dialogue(store,{'user_id':'P1','experiment_id':'r'},item)
            self.assertEqual(gen.call_count,6)
            self.assertEqual([c.args[0] for c in gen.call_args_list],['EVAL_OPPONENT','P1']*3)
            self.assertEqual([c.kwargs['speech_style_id'] for c in gen.call_args_list],['neutral','frank']*3)
            self.assertEqual(len(result['data']['messages']),6)
            ratings={t:{'conclusion':5,'reason':None,'likeness':4,'comment':'全文'} for t in ('2','4','6')}
            result['data']['ratings']=ratings
            validate_item('dialogue',slot,result['data'],True)
            with patch('database.get_spreadsheet',return_value=backend),patch('dialogue_data_interface.fetch_dialogue_persona'),patch('database.get_speech_style'),patch('dialogue_generator.generate_dialogue_turn') as gen:
                generate_dialogue(store,{'user_id':'P1','experiment_id':'r'},result)
                gen.assert_not_called()

    def test_aggregate_excludes_missing_unrateable_and_drafts(self):
        data=news_data()
        rows=[dict(checkpoint='T0',evaluation_type='news',completed=True,data=data),
              dict(checkpoint='T0',evaluation_type='news',completed=False,data=data),
              dict(checkpoint='T1',evaluation_type='dialogue',completed=True,
                   data={'theme_kind':'baseball','ratings':{'2':{'conclusion':5,'reason':None,'likeness':3},
                        '4':{'conclusion':3,'reason':None,'likeness':5}}})]
        result=aggregate(rows)
        news=next(r for r in result if r['時点']=='T0' and r['種類']=='ニュース')
        self.assertEqual((news['match'],news['reason'],news['match_n']),(0,4,1))
        baseball=next(r for r in result if r['時点']=='T1' and r['種類']=='野球・DeNA')
        self.assertEqual((baseball['conclusion'],baseball['reason'],baseball['likeness']),(4,None,4))
        self.assertTrue(all(r['match'] is None for r in result if r['時点']=='T3'))
        from research_data import csv_bytes
        self.assertIn('ANSWER_MUST_NOT_LEAK',csv_bytes(rows).decode('utf-8-sig'))

    def test_experiment_storage_not_in_learning_sources(self):
        from migration_tools.schema import TABLES
        self.assertNotIn('experiment',str(TABLES))
        for name in ('value_rag.py','value_learning.py','correction_worker.py'):
            self.assertNotIn('experiment.evaluations',Path(name).read_text(encoding='utf-8'))


if __name__=='__main__':unittest.main()
