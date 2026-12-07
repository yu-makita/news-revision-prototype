"""隔離PostgreSQL上で評価専用の進行と明示的な取り込みを検証する。"""
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from migration_tools.integration.runtime_tests import local_connection
from migration_tools.integration.experiment_tests import candidates
from postgres_storage import PostgresDatabase, _connection
from experiment_evaluation import EvaluationExperimentStore, PROTOCOL
from experiment_progress import AutomaticExperimentStore
from experiment_results import comparison_rows,evaluation_rows
from experiment_usage import record_completed_usage
from value_store import ValueStore


class EvaluationPostgresTests(unittest.TestCase):
    # 本番と区別されたローカルDBに固定し最後に全変更を戻す関数
    def setUp(self):
        self.conn=local_connection()
        self.outer=self.conn.transaction(force_rollback=True);self.outer.__enter__()
        self.token=_connection.set(self.conn)
        self.backend=PostgresDatabase(local_connection)
        self.uid=self.conn.execute('SELECT user_id FROM app.participants ORDER BY user_id LIMIT 1').fetchone()[0]
        self.store=EvaluationExperimentStore(self.backend,user_id=self.uid)
        self.db=patch('database.get_spreadsheet',return_value=self.backend);self.db.start()
        self.flags=patch.dict('os.environ',{'VALUE_SCHEMA_V2_ENABLED':'1','CORRECTION_DEFERRED_SYNC_ENABLED':'1','RAG_BACKEND':'pgvector'});self.flags.start()
        self.run=self.store.ensure_run(self.uid);self.eid=self.run['experiment_id']

    # テストの保存をすべてロールバックする関数
    def tearDown(self):
        self.flags.stop();self.db.stop();_connection.reset(self.token)
        self.outer.__exit__(None,None,None);self.conn.close()

    # 保存仕様を満たす本人回答と予測を生成する関数
    def news_data(self, point, slot):
        return {'conditions':{'learning':False},'news':{'news_id':f'{point}-{slot}','title':'記事','summary':'記事の事実'},
            'candidates':candidates(),'actual':{'opinion_id':'3','opinion_text':'意見3','reason':'本人の理由',
            'reason_candidates':['選んだ理由','UNSELECTED_AI_REASON','別候補'],'selected_reasons':['選んだ理由'],
            'free_reason':'本人の自由記述','other_selected':True,'other_reason':'本人のその他'},
            'prediction':{'predicted_opinion_id':'4','predicted_opinion_text':'意見4','prediction_reason':'AI_PREDICTION_REASON'},
            'reason_score':4}

    # 一つの時点の5ニュースと3テーマを確定する関数
    def finish_point(self,point):
        for slot in range(1,6):
            self.store.save(self.eid,point,'news',slot,self.news_data(point,slot),completed=True)
        for slot,theme in enumerate(('baseball','experience','random_news'),1):
            d={'conditions':{'learning':False},'theme_kind':theme,'theme':'テーマ','news':{},'messages':[
                {'turn':i,'role':'self' if i%2==0 else 'opponent','content':'AI_DIALOGUE_CONTENT'} for i in range(1,7)],
                'ratings':{t:{'conclusion':5,'reason':None,'likeness':4} for t in ('2','4','6')}}
            self.store.save(self.eid,point,'dialogue',slot,d,completed=True)

    # 強制学習なしの全32枠と開始操作と固定スナップショットを検証する関数
    def test_full_cycle_manual_start_and_fixed_snapshot(self):
        self.assertEqual(self.store.ensure_run(self.uid)['experiment_id'],self.eid)
        baseline=self.store.usage(self.uid)
        for point in ('T0','T1','T2','T3'):
            state,_=self.store.state(self.eid)
            self.assertEqual((state['phase'],state['point']),('ready',point))
            with self.assertRaises(ValueError):self.store.save(self.eid,point,'news',1,self.news_data(point,1))
            checkpoint=self.store.start_checkpoint(self.eid,point)
            snapshot=copy.deepcopy(checkpoint['snapshot'])
            record_completed_usage(self.uid,'news_answer','session-'+point,'n')
            record_completed_usage(self.uid,'news_answer','session-'+point,'n')
            record_completed_usage(self.uid,'dialogue_session','dialogue-'+point)
            record_completed_usage(self.uid,'dialogue_session','dialogue-'+point)
            self.assertEqual(self.store.start_checkpoint(self.eid,point)['snapshot'],snapshot)
            if point!='T3':
                with self.assertRaises(ValueError):self.store.start_checkpoint(self.eid,{'T0':'T1','T1':'T2','T2':'T3'}[point])
            self.finish_point(point)
        state,rows=self.store.state(self.eid)
        self.assertEqual((state['phase'],len(rows)),('complete',32))
        usage=self.store.usage(self.uid)
        self.assertEqual((usage['news_usage'],usage['dialogue_usage']),(baseline['news_usage']+4,baseline['dialogue_usage']+4))
        self.assertEqual(usage['news_usage'],usage['observed_news_usage'])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM experiment.learning_steps WHERE experiment_id=%s',(self.eid,)).fetchone()[0],0)
        summary=comparison_rows(rows,self.store.checkpoints(self.eid))
        self.assertEqual(next(r for r in summary if r['時点']=='T0' and r['種類']=='ニュース')['axis_distance'],1)
        self.assertIn('evaluation_started_at',evaluation_rows(rows,self.store.checkpoints(self.eid))[0])
        self.assertTrue(self.store.activity_after(self.eid,'2000-01-01T00:00:00Z'))

    # T0後T1前の取り込みと再実行と同期と原本保持を検証する関数
    def test_import_atomic_idempotent_and_no_ai_learning(self):
        self.store.start_checkpoint(self.eid,'T0');self.finish_point('T0')
        before=self.conn.execute('SELECT evaluation_id,data FROM experiment.evaluations WHERE experiment_id=%s ORDER BY evaluation_id',(self.eid,)).fetchall()
        preview=self.store.import_preview(self.eid,['T0'])
        self.assertEqual(len(preview),5)
        self.assertTrue(all(not r['imported_at'] for r in preview))
        with patch('correction_jobs.CorrectionJobs.enqueue',side_effect=RuntimeError('injected')):
            with self.assertRaises(RuntimeError):self.store.import_evaluations(self.eid,['T0'],[r['evaluation_id'] for r in self.store.import_preview(self.eid,['T0'])])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM experiment.evaluation_imports WHERE experiment_id=%s',(self.eid,)).fetchone()[0],0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM app.correction_evidence WHERE correction_id LIKE 'experiment-evaluation:%%'").fetchone()[0],0)
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],[r['evaluation_id'] for r in self.store.import_preview(self.eid,['T0'])]),5)
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],[r['evaluation_id'] for r in self.store.import_preview(self.eid,['T0'])]),0)
        self.assertEqual(self.store.usage(self.uid)['registered_imports'],5)
        self.assertEqual(self.store.usage(self.uid)['imported_evaluations'],0)
        self.assertEqual(self.store.state(self.eid)[0]['phase'],'ready')
        self.conn.execute("UPDATE private.correction_jobs SET status='dead' WHERE correction_id LIKE 'experiment-evaluation:%%'")
        self.assertEqual(self.store.retry_import_jobs(self.eid,['T0']),5)
        self.assertEqual(self.store.retry_import_jobs(self.eid,['T0']),0)
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],[r['evaluation_id'] for r in self.store.import_preview(self.eid,['T0'])]),0)
        from research_data import ResearchReader
        counts=ResearchReader(self.backend).history_counts(self.uid)
        self.assertEqual(counts.get('実験評価データ取り込み'),5)
        batch=self.conn.execute('SELECT progress FROM experiment.evaluation_imports WHERE experiment_id=%s LIMIT 1',(self.eid,)).fetchone()[0]
        self.assertEqual(batch['import_batch_size'],5)

        projections=[]
        report=ValueStore(self.backend).sync(self.uid,save_fn=lambda **kwargs:projections.append(kwargs))
        self.assertEqual(report['failed'],0)
        text='\n'.join(p['text'] for p in projections if str(p['metadata'].get('correction_id','')).startswith('experiment-evaluation:'))
        for good in ('意見3','選んだ理由','本人の自由記述','本人のその他'):self.assertIn(good,text)
        for bad in ('UNSELECTED_AI_REASON','AI_PREDICTION_REASON','AI_DIALOGUE_CONTENT'):self.assertNotIn(bad,text)
        from correction_worker import run_one
        from correction_jobs import CorrectionJobs
        jobs=CorrectionJobs(self.backend)
        for _ in range(5):
            result=run_one(jobs,sync_fn=lambda uid,store:store.sync(uid,save_fn=lambda **kwargs:None))
            self.assertTrue(result['processed']);self.assertTrue(result['success'])
        self.assertEqual(self.store.usage(self.uid)['imported_evaluations'],5)
        t1=self.store.start_checkpoint(self.eid,'T1')
        self.assertEqual(t1['snapshot']['imported_evaluations'],5)
        self.assertEqual(before,self.conn.execute('SELECT evaluation_id,data FROM experiment.evaluations WHERE experiment_id=%s ORDER BY evaluation_id',(self.eid,)).fetchall())
        self.assertTrue(all(r['sync_status']=='succeeded' for r in self.store.import_preview(self.eid,['T0'])))

    # 評価途中の取り込みが本人確定済みに限定され影響を記録することを検証する関数
    def test_active_import_and_unknown_historical_snapshot(self):
        self.store.start_checkpoint(self.eid,'T0')
        item=self.store.save(self.eid,'T0','news',1,self.news_data('T0',1))
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],[r['evaluation_id'] for r in self.store.import_preview(self.eid,['T0'])]),1)
        progress=self.conn.execute('SELECT progress FROM experiment.evaluation_imports WHERE evaluation_id=%s',(item['evaluation_id'],)).fetchone()[0]
        self.assertTrue(progress['affected_active_evaluation'])
        self.assertEqual(progress['point'],'T0')
        old=AutomaticExperimentStore(self.backend,user_id=self.uid).ensure_run(self.uid)
        self.assertNotEqual(old['experiment_id'],self.eid)
        self.assertTrue(self.store.state(old['experiment_id'])[0]['legacy'])
        self.assertTrue(all(r['news_usage']=='不明' for r in comparison_rows([],[])))
        with self.assertRaises(ValueError):self.store.start_checkpoint(old['experiment_id'],'T0')

    # 5件から任意の3件を選び完了後に残り2件だけ選べることを検証する関数
    def test_three_of_five_status_history_and_checkpoint_counts(self):
        from experiment_results import import_groups
        from correction_jobs import CorrectionJobs
        from correction_worker import run_one
        self.store.start_checkpoint(self.eid,'T0');self.finish_point('T0')
        rows=self.store.import_preview(self.eid,['T0'])
        selected=[rows[i]['evaluation_id'] for i in (0,2,4)]
        dialogue_id=self.conn.execute("SELECT evaluation_id FROM experiment.evaluations WHERE experiment_id=%s AND evaluation_type='dialogue' LIMIT 1",(self.eid,)).fetchone()[0]
        with self.assertRaises(ValueError):self.store.import_evaluations(self.eid,['T0'],[dialogue_id])
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],selected),3)
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],selected),0)
        pending,processing,finished=import_groups(self.store.import_preview(self.eid,['T0']))
        self.assertEqual((len(pending),len(processing),len(finished)),(2,3,0))
        self.assertEqual({r['slot'] for r in pending},{2,4})
        self.assertEqual(self.store.import_preview(self.eid,['T1']),[])
        jobs=CorrectionJobs(self.backend)
        failed=run_one(jobs,sync_fn=lambda uid,store:{'failed':1})
        self.assertFalse(failed['success'])
        preview=self.store.import_preview(self.eid,['T0'])
        self.assertTrue(any(r['sync_status']=='retry' for r in preview))
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],selected),0)
        self.assertEqual(self.store.retry_import_jobs(self.eid,['T0']),1)
        for _ in range(3):
            self.assertTrue(run_one(jobs,sync_fn=lambda uid,store:store.sync(uid,save_fn=lambda **kwargs:None))['success'])
        preview=self.store.import_preview(self.eid,['T0'])
        pending,processing,finished=import_groups(preview)
        self.assertEqual((len(pending),len(processing),len(finished)),(2,0,3))
        self.assertTrue(all(r['synced_at'] is not None for r in finished))
        times={str(r['evaluation_id']):r['synced_at'] for r in finished}
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],selected),0)
        self.assertEqual(self.store.retry_import_jobs(self.eid,['T0']),0)
        self.assertFalse(run_one(jobs)['processed'])
        for r in finished:
            source=self.conn.execute('SELECT data FROM experiment.evaluations WHERE evaluation_id=%s',(r['evaluation_id'],)).fetchone()[0]
            self.assertEqual(r['payload']['opinion_text'],source['actual']['opinion_text'])
            stored=self.conn.execute('SELECT synced_at FROM experiment.evaluation_imports WHERE evaluation_id=%s',(r['evaluation_id'],)).fetchone()[0]
            self.assertEqual(stored,times[str(r['evaluation_id'])])
        self.assertEqual(self.store.usage(self.uid)['imported_evaluations'],3)
        checkpoint=self.store.start_checkpoint(self.eid,'T1')
        self.assertEqual(checkpoint['snapshot']['imported_evaluations'],3)
        summary=comparison_rows(self.store.state(self.eid)[1],self.store.checkpoints(self.eid))
        self.assertEqual(next(r for r in summary if r['時点']=='T1')['imported_evaluations'],3)
        self.assertEqual(next(r for r in summary if r['時点']=='T0')['imported_evaluations'],0)
        with self.assertRaises(ValueError):self.store.import_evaluations(self.eid,['T1'],selected)

    # 本人が選んだニュース回答だけがpgvector検索へ到達することを検証する関数
    def test_selected_answer_reaches_pgvector_and_canonical_rag(self):
        from migration_tools.integration.outbox_tests import OutboxRuntimeTests
        from correction_jobs import CorrectionJobs
        from correction_worker import run_one
        from value_rag import fetch_value_rag
        rag=OutboxRuntimeTests.enable_rag(self)
        self.store.start_checkpoint(self.eid,'T0')
        item=self.store.save(self.eid,'T0','news',1,self.news_data('T0',1))
        self.assertFalse(any(str(h['fields'].get('correction_id','')).startswith('experiment-evaluation:')
            for h in rag.search(self.uid,'near','correction',top_k=100)['result']['hits']))
        self.store.import_evaluations(self.eid,['T0'],[item['evaluation_id']])
        self.assertTrue(run_one(CorrectionJobs(self.backend),sync_fn=lambda uid,store:store.sync(uid,save_fn=rag.save))['success'])
        hits=rag.search(self.uid,'near','correction',top_k=100)['result']['hits']
        imported=[h for h in hits if str(h['fields'].get('correction_id','')).startswith('experiment-evaluation:')]
        self.assertEqual(len(imported),1)
        with patch('value_rag.search_memories',side_effect=rag.search):
            result=fetch_value_rag(self.uid,'near',top_k=100,store=ValueStore(self.backend))
        memory='\n'.join(result['topic_memories'])
        self.assertIn('本人の自由記述',memory);self.assertIn('選んだ理由',memory)
        self.assertNotIn('UNSELECTED_AI_REASON',memory);self.assertNotIn('AI_PREDICTION_REASON',memory)
        before=self.conn.execute('SELECT count(*) FROM rag.pgvector_versions').fetchone()[0]
        self.assertEqual(self.store.import_evaluations(self.eid,['T0'],[item['evaluation_id']]),0)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM rag.pgvector_versions').fetchone()[0],before)

    # 新規参加者をゼロから計数し保存済み訂正と再送を正しく扱う関数
    def test_new_participant_exact_usage_and_corrections(self):
        from database import register_user
        from value_models import correction_record
        uid=register_user({'display_name':'隔離テスト参加者'})
        store=EvaluationExperimentStore(self.backend,user_id=uid)
        first=store.usage(uid)
        self.assertTrue(first['usage_complete'])
        self.assertEqual((first['news_usage'],first['dialogue_usage'],first['dialogue_corrections']),(0,0,0))
        from experiment_usage import record_normal_usage
        record_normal_usage(uid,'news_answer','abandoned-news','article')
        record_normal_usage(uid,'dialogue_session','abandoned-dialogue')
        self.assertEqual((store.usage(uid)['news_usage'],store.usage(uid)['dialogue_usage']),(0,0))
        record_completed_usage(uid,'news_answer','normal-session','article')
        record_completed_usage(uid,'news_answer','normal-session','article')
        record_completed_usage(uid,'dialogue_session','normal-dialogue')
        record_completed_usage(uid,'dialogue_session','normal-dialogue')
        value_store=ValueStore(self.backend)
        record=correction_record(user_id=uid,correction_id='normal-dialogue-correction',source_type='dialogue',
            session_id='normal-dialogue',context_title='話題',context_text='話題',original_ai_text='元発言',
            user_corrected_text='本人の訂正',has_user_correction=True,final_type='style',selected_type='style')
        value_store.stage('correction_evidence',record)
        value_store.stage('correction_evidence',record)
        record2=correction_record(user_id=uid,correction_id='normal-news-correction',source_type='news',
            session_id='normal-session',context_title='記事',context_text='記事',original_ai_text='',
            user_corrected_text='本人の補足',has_user_correction=True,final_type='news_opinion',selected_type='unknown')
        value_store.stage('correction_evidence',record2)
        usage=store.usage(uid)
        self.assertEqual((usage['news_usage'],usage['dialogue_usage'],usage['dialogue_corrections'],usage['news_corrections']),(1,1,1,1))
        run=store.ensure_run(uid)
        checkpoint=store.start_checkpoint(run['experiment_id'],'T0')
        record_completed_usage(uid,'dialogue_session','second-dialogue')
        self.assertEqual(store.start_checkpoint(run['experiment_id'],'T0')['snapshot']['dialogue_usage'],1)
        self.assertEqual(store.usage(uid)['dialogue_usage'],2)
        # 評価保存だけではRAG原本もジョブも増やさない。
        before=self.conn.execute('SELECT count(*) FROM private.correction_jobs').fetchone()[0]
        store.save(run['experiment_id'],'T0','news',1,self.news_data('T0',1))
        self.assertEqual(self.conn.execute('SELECT count(*) FROM private.correction_jobs').fetchone()[0],before)
        self.assertEqual(store.usage(uid)['registered_imports'],0)

    # 文章編集なしの選択回答8件も同じ訂正IDで重複せず計上することを検証する関数
    def test_selected_opinions_count_without_text_edits(self):
        from value_models import correction_record
        from database import save_correction,register_user
        uid=register_user({'display_name':'意見件数テスト'})
        store=EvaluationExperimentStore(self.backend,user_id=uid)
        values=ValueStore(self.backend)
        for index in range(8):
            cid=save_correction(session_id='count-session-'+str(index),user_id=uid,news_id='n'+str(index),
                opinion_candidates=candidates(),prediction={'predicted_opinion_id':'4','predicted_opinion_text':'意見4'},
                selected_opinion_id='3',selected_opinion_text='意見3',correction_text='',
                ai_generated_opinion='意見3',user_final_opinion='意見3',ai_difference_reason='',user_final_difference_reason='')
            values.stage('correction_evidence',correction_record(user_id=uid,correction_id=cid,source_type='news',
                session_id='count-session-'+str(index),context_title='記事',context_text='',original_ai_text='意見4',
                user_corrected_text='',has_user_correction=False,selected_opinion_text='意見3',
                user_final_opinion='意見3',selected_type='unknown',final_type='news_opinion'))
        usage=store.usage(uid)
        self.assertEqual(usage['news_corrections'],8)
        self.assertEqual(usage['news_text_corrections'],0)

    # 010の再適用で記録と計測開始日時を変更しないことを検証する関数
    def test_additive_migration_rerun(self):
        before=self.conn.execute('SELECT * FROM experiment.usage_tracking').fetchall()
        ddl=Path('migration_tools/010_experiment_evaluation_only.sql').read_text(encoding='utf-8')
        self.conn.execute(ddl[ddl.index('BEGIN;')+6:ddl.rindex('COMMIT;')])
        self.assertEqual(before,self.conn.execute('SELECT * FROM experiment.usage_tracking').fetchall())
        self.assertEqual(self.store.ensure_run(self.uid)['experiment_id'],self.eid)


if __name__=='__main__':
    result=unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(EvaluationPostgresTests))
    print(json.dumps({'suite':'experiment_evaluation','tests':result.testsRun,'success':result.wasSuccessful()}))
    raise SystemExit(not result.wasSuccessful())
