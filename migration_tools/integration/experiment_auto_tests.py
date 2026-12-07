"""隔離PostgreSQLだけで自動進行と学習保存の原子性を検証する。"""
import copy
import json
import unittest
from unittest.mock import patch
from contextlib import contextmanager
from migration_tools.integration.runtime_tests import local_connection
from migration_tools.integration.experiment_tests import candidates
from postgres_storage import PostgresDatabase, _connection
from experiment_progress import AutomaticExperimentStore


class AutomaticPostgresTests(unittest.TestCase):
    # 本番と区別されたローカル接続を固定して最後に全変更を戻す関数
    def setUp(self):
        self.conn = local_connection()
        self.outer = self.conn.transaction(force_rollback=True)
        self.outer.__enter__()
        self.token = _connection.set(self.conn)
        self.backend = PostgresDatabase(local_connection)
        self.uid = self.conn.execute('SELECT user_id FROM app.participants ORDER BY user_id LIMIT 1').fetchone()[0]
        self.store = AutomaticExperimentStore(self.backend,user_id=self.uid)
        self.db = patch('database.get_spreadsheet',return_value=self.backend)
        self.db.start()
        self.settings = patch.dict('os.environ',{'VALUE_SCHEMA_V2_ENABLED':'1','CORRECTION_DEFERRED_SYNC_ENABLED':'1','RAG_BACKEND':'pgvector'})
        self.settings.start()
        self.run = self.store.ensure_run(self.uid)
        self.eid = self.run['experiment_id']

    # テストの保存を全てロールバックする関数
    def tearDown(self):
        self.settings.stop()
        self.db.stop()
        _connection.reset(self.token)
        self.outer.__exit__(None,None,None)
        self.conn.close()

    # 保存形式に合うニュース評価データを作成する関数
    def news_data(self, nid):
        return {'conditions':{'learning':False},'news':{'news_id':nid,'title':'評価記事','summary':'概要'},'candidates':candidates(),
                'actual':{'opinion_id':'3','opinion_text':'意見3','reason':'本人の理由'},
                'prediction':{'predicted_opinion_id':'4','predicted_opinion_text':'意見4','prediction_reason':'予測理由'},'reason_score':4}

    # 同一参加者の再開と全段階と実験内訂正だけの計数を検証する関数
    def test_full_cycle_atomic_learning_and_resume(self):
        self.assertEqual(self.store.ensure_run(self.uid)['experiment_id'], self.eid)
        for point,target in (('T0',0),('T1',3),('T2',6),('T3',10)):
            state,rows = self.store.state(self.eid)
            self.assertEqual((state['phase'],state['point'],state['corrections']),('evaluation',point,target))
            self.store.ensure_checkpoint(self.run,state)
            for slot in range(1,6):
                item = self.store.save(self.eid,point,'news',slot,self.news_data(f'{point}-news-{slot}'),completed=True)
                self.assertEqual(item['checkpoint'],point)
            for slot,theme in enumerate(('baseball','experience','random_news'),1):
                data = {'conditions':{'learning':False},'theme_kind':theme,'theme':'話題','news':{},'opponent':'fixed',
                        'messages':[{'turn':i,'role':'self' if i%2==0 else 'opponent','content':'発言'} for i in range(1,7)],
                        'ratings':{t:{'conclusion':5,'reason':None,'likeness':4} for t in ('2','4','6')}}
                self.store.save(self.eid,point,'dialogue',slot,data,completed=True)
            next_count = {'T0':3,'T1':6,'T2':10}.get(point)
            if next_count is None: break
            for index in range(target,next_count):
                item = self.store.learning_step(self.eid)
                d = self.news_data('learning-'+str(index))
                d['response']={'selected_opinion_id':'3','selected_opinion_text':'意見3','correction_text':'本人の訂正'}
                d['review']={'user_opinion':'本人意見','difference_reason':'AIの推論'}
                item = self.store.save_learning_draft(self.eid,item,d)
                # 保存直前の失敗では原本も実験回数も増えない。
                before = self.conn.execute('SELECT count(*) FROM app.news_opinion_records').fetchone()[0]
                with patch('correction_persistence.save_news_records',side_effect=RuntimeError('injected')):
                    with self.assertRaises(RuntimeError):self.store.finish_learning(self.run,item,'最終意見','本人理由',[],reason_category='状況によって判断が変わる')
                self.assertEqual(self.conn.execute('SELECT count(*) FROM app.news_opinion_records').fetchone()[0],before)
                self.assertEqual(self.store.state(self.eid)[0]['corrections'],index)
                if index == 0:
                    original_connection = self.store.connection
                    # 訂正原本保存後の実験識別情報だけを失敗させる関数
                    @contextmanager
                    def fail_final_link(write=False):
                        with original_connection(write) as cursor:
                            class CursorProxy:
                                # 通常の読取操作を実カーソルへ転送する関数
                                def __getattr__(self, name):
                                    return getattr(cursor, name)
                                # 実験識別情報の更新時だけ失敗する関数
                                def execute(self, query, params=None):
                                    if 'SET correction_id=' in query:
                                        raise RuntimeError('link failure')
                                    return cursor.execute(query, params)
                            yield CursorProxy()
                    with patch.object(self.store,'connection',fail_final_link):
                        with self.assertRaises(RuntimeError):
                            self.store.finish_learning(self.run,item,'最終意見','本人理由',[],reason_category='状況によって判断が変わる')
                    self.assertEqual(self.conn.execute('SELECT count(*) FROM app.news_opinion_records').fetchone()[0],before)
                    self.assertEqual(self.store.state(self.eid)[0]['corrections'],0)
                cid = self.store.finish_learning(self.run,item,'最終意見','本人理由',[],reason_category='状況によって判断が変わる')
                self.assertEqual(self.store.finish_learning(self.run,item,'最終意見','本人理由',[],reason_category='状況によって判断が変わる'),cid)
                with self.assertRaises(ValueError):self.store.finish_learning(self.run,item,'保存後の変更','本人理由',[],reason_category='状況によって判断が変わる')
                self.assertEqual(self.conn.execute('SELECT count(*) FROM app.news_opinion_records').fetchone()[0],before+1)
                encoded=self.conn.execute('SELECT opinion_candidates_json FROM app.news_opinion_records WHERE user_id=%s AND correction_id=%s',(self.uid,cid)).fetchone()[0]
                self.assertEqual(json.loads(encoded)['participant_feedback'],{'category':'状況によって判断が変わる','text':'本人理由'})
                if index == 0:
                    from value_store import ValueStore
                    projections=[]
                    report=ValueStore(self.backend).sync(self.uid,save_fn=lambda **kwargs:projections.append(kwargs))
                    self.assertEqual(report['failed'],0)
                    projection=next(m for m in projections if m['metadata'].get('correction_id')==cid and m['memory_type']=='correction')
                    self.assertIn('状況によって判断が変わる',projection['text'])
                    self.assertIn('本人理由',projection['text'])
                    self.assertNotIn('AIの推論',projection['text'])

                # ジョブが未完了の間は次の評価を許可しない。
                if index+1==next_count:
                    self.assertGreater(self.store.pending_learning(self.eid),0)
                    with self.assertRaises(ValueError):self.store.save(self.eid,{'T0':'T1','T1':'T2','T2':'T3'}[point],'news',1,self.news_data('too-early'))
                self.conn.execute("UPDATE private.correction_jobs SET status='succeeded' WHERE correction_id=%s",(cid,))
        state,rows = self.store.state(self.eid)
        self.assertEqual((state['phase'],state['corrections'],len(rows)),('complete',10,32))
        self.assertEqual(self.store.ensure_run(self.uid)['experiment_id'],self.eid)
        rows,total=self.store.results(self.eid,self.uid)
        self.assertEqual(total,32)
        self.assertTrue({'user_id','name','correction_count','count_source','snapshot'}.issubset(rows[0]))
        # 通常モードを想定した別の訂正IDは進捗に含めない。
        self.assertEqual(self.conn.execute('SELECT count(*) FROM experiment.learning_steps WHERE experiment_id=%s AND correction_id IS NOT NULL',(self.eid,)).fetchone()[0],10)

    # 旧T0の実験名や開始日時や回答を変更せず関連付けることを検証する関数
    def test_existing_t0_adoption_without_overwriting(self):
        self.conn.execute('DELETE FROM experiment.automatic_runs WHERE user_id=%s',(self.uid,))
        before=self.conn.execute('SELECT row_to_json(r) FROM experiment.runs r WHERE experiment_id=%s',(self.eid,)).fetchone()[0]
        restored=self.store.ensure_run(self.uid)
        self.assertEqual(restored['experiment_id'],self.eid)
        after=self.conn.execute('SELECT row_to_json(r) FROM experiment.runs r WHERE experiment_id=%s',(self.eid,)).fetchone()[0]
        self.assertEqual(before,after)

    # 他参加者の実験を本人用ストアで取得できないことを検証する関数
    def test_other_participant_rejected_and_draft_cas(self):
        with self.assertRaises(PermissionError):self.store.ensure_run('OTHER')
        state,_ = self.store.state(self.eid)
        self.store.ensure_checkpoint(self.run,state)
        data = self.news_data('n1')
        item = self.store.save(self.eid,'T0','news',1,data)
        updated = self.store.save(self.eid,'T0','news',1,data,item)
        with self.assertRaises(ValueError):self.store.save(self.eid,'T0','news',1,data,item)
        with self.assertRaises(ValueError):self.store.save(self.eid,'T1','news',1,data,updated)


if __name__=='__main__':
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(AutomaticPostgresTests))
    print(json.dumps({'suite':'experiment_auto','tests':result.testsRun,'success':result.wasSuccessful()}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
