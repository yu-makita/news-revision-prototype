"""Local-only PostgreSQL tests; no production connection or external AI."""
import copy
from datetime import datetime,timezone
import hashlib
import json
import unittest
import uuid
from unittest.mock import patch

from psycopg import sql
from migration_tools.integration.runtime_tests import local_connection
from postgres_storage import PostgresDatabase
from experiment_store import ExperimentStore
from experiment_protocol import prepare_news,predict_news,prepare_dialogue,generate_dialogue
from evaluation_context import evaluation_run


def candidates():
    return {'generation_version':'axis_v2','is_fallback':False,'main_issue':'新しい技術を取り入れたいと思いますか？',
        'left_label':'慎重','right_label':'積極的','axis_positions':list(range(1,8)),
        'opinion_ids':[str(n) for n in range(1,11)],'gradient_opinions':[f'意見{n}' for n in range(1,8)],
        'alternative_perspectives':[{'opinion':f'意見{n}','perspective':f'視点{n}'} for n in range(8,11)],
        'self_check':dict(natural_axis=True,ordered=True,distinct=True,question_natural=True,question_aligned=True)}


class ExperimentPostgresTests(unittest.TestCase):
    def setUp(self):
        self.backend=PostgresDatabase(local_connection)
        self.store=ExperimentStore(self.backend)
        self.patch=patch('database.get_spreadsheet',return_value=self.backend);self.patch.start()
        with self.backend.connection() as conn:
            self.uid=conn.execute('SELECT user_id FROM app.participants ORDER BY user_id LIMIT 1').fetchone()[0]
        self.before=self.fingerprints()
        self.eid=str(uuid.uuid4())
        self.store.create(self.eid,'隔離実験',self.uid,datetime.now(timezone.utc),0,'ローカル検証')
        self.run=self.store.run(self.eid)
        self.store.checkpoint(self.eid,'T0',0,self.store.counts(self.uid))

    def tearDown(self):
        self.patch.stop()
        with local_connection() as conn:
            conn.execute('DELETE FROM experiment.automatic_runs WHERE experiment_id=%s',(self.eid,))
            conn.execute('DELETE FROM experiment.learning_steps WHERE experiment_id=%s',(self.eid,))
            conn.execute('DELETE FROM experiment.evaluations WHERE experiment_id=%s',(self.eid,))
            conn.execute('DELETE FROM experiment.checkpoints WHERE experiment_id=%s',(self.eid,))
            conn.execute('DELETE FROM experiment.runs WHERE experiment_id=%s',(self.eid,))
        self.assertEqual(self.before,self.fingerprints())

    def fingerprints(self):
        with local_connection() as conn:
            tables=conn.execute("SELECT schemaname,tablename FROM pg_tables WHERE schemaname IN ('app','rag','private') ORDER BY 1,2").fetchall()
            return {f'{schema}.{name}':conn.execute(sql.SQL("SELECT md5(coalesce(string_agg(row_to_json(t)::text,'|' ORDER BY row_to_json(t)::text),'')) FROM {} t").format(sql.Identifier(schema,name))).fetchone()[0] for schema,name in tables}

    def news(self):
        articles=self.store.news(self.uid)
        self.assertTrue(articles)
        return articles[0]

    def test_dedicated_persistence_cas_idempotency_filters_and_full_csv(self):
        self.store.create(self.eid,'隔離実験',self.uid,datetime.now(timezone.utc),0,'同じ要求')
        self.assertEqual(len([r for r in self.store.runs(self.uid) if str(r['experiment_id'])==self.eid]),1)
        with patch('opinion_generator.generate_opinion_candidates',return_value=candidates()):
            item=prepare_news(self.store,self.run,'T0',1,self.news())
        data=copy.deepcopy(item['data'])
        data['actual']={'opinion_id':'3','opinion_text':'意見3','reason':'本人理由\n全文','answered_at':'2026-12-02T00:00:00Z'}
        answered=self.store.save(self.eid,'T0','news',1,data,item)
        with self.assertRaises(ValueError): self.store.save(self.eid,'T0','news',1,data,item)
        prediction={'predicted_opinion_id':'3','predicted_opinion_text':'意見3','prediction_reason':'予測理由\n全文'}
        with patch('opinion_generator.predict_user_opinion',return_value=prediction) as predict:
            predicted=predict_news(self.store,self.run,answered)
            self.assertNotIn('本人理由',str(predict.call_args))
        data=copy.deepcopy(predicted['data']);data.update(reason_score=5,comment='コメント\n全文')
        saved=self.store.save(self.eid,'T0','news',1,data,predicted,True)
        with self.assertRaises(ValueError):self.store.save(self.eid,'T0','news',1,data,saved,True)
        rows,total=self.store.results(self.eid,self.uid,'T0','news')
        self.assertEqual(total,1);self.assertEqual(rows[0]['data']['comment'],'コメント\n全文')
        self.assertEqual(self.store.results(self.eid,point='T1')[1],0)
        self.assertEqual(self.store.results(self.eid,kind='dialogue')[1],0)
        summary=self.store.aggregates(self.eid)
        first=next(r for r in summary if r['時点']=='T0' and r['種類']=='ニュース')
        self.assertEqual((first['match'],first['reason']),(1,5))
        from research_data import csv_bytes
        self.assertIn('予測理由',csv_bytes(rows).decode('utf-8-sig'))
        from streamlit.testing.v1 import AppTest
        script = '''
import streamlit as st
from unittest.mock import patch
from migration_tools.integration.runtime_tests import local_connection
from postgres_storage import PostgresDatabase
from experiment_evaluation import EvaluationExperimentStore
from pages.experiment_page import show_experiment_page
st.session_state._admin_authenticated=True
store=EvaluationExperimentStore(PostgresDatabase(local_connection))
with patch('pages.experiment_page.ExperimentStore',return_value=store), patch('experiment_evaluation.EvaluationExperimentStore',return_value=store):
    show_experiment_page()
'''
        app=AppTest.from_string(script,default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertEqual(len(app.tabs),2)
        next(w for w in app.selectbox if w.label=='結果を確認する実験').select(self.eid).run()
        self.assertFalse(app.error)
        self.assertTrue(app.table)  # Existing full evaluation payload remains readable.
        self.assertTrue(any('予測理由' in str(t.value) for t in app.table))
        self.assertEqual(len(app.get('download_button')),2)

    def test_actual_read_only_sql_and_all_normal_writes_rejected(self):
        from pinecone_client import save_memory,update_memory,delete_memory
        from correction_jobs import CorrectionJobs
        from value_store import ValueStore
        with evaluation_run(self.uid,self.backend):
            with self.backend.connection() as conn:
                self.assertEqual(conn.execute('SHOW transaction_read_only').fetchone()[0],'on')
                conn.execute('SELECT count(*) FROM rag.pgvector_memories').fetchone()
                with self.assertRaises(Exception),conn.transaction():
                    conn.execute("UPDATE app.participants SET age=age WHERE user_id=%s",(self.uid,))
            actions=[lambda:self.backend.append('sessions',{'user_id':self.uid}),
                lambda:self.backend.append('daily_news',{'news_id':'forbidden'}),
                lambda:self.backend.append('corrections',{'user_id':self.uid}),
                lambda:self.backend.put_value('value_feedback',{'user_id':self.uid}),
                lambda:ValueStore(self.backend).sync(self.uid),
                lambda:save_memory('m',self.uid,'correction','text'),
                lambda:update_memory('m',self.uid,'correction','text'),
                lambda:delete_memory(self.uid,'m'),
                lambda:CorrectionJobs(self.backend).enqueue(self.uid,'revision','x')]
            for action in actions:
                with self.assertRaises(PermissionError):action()
            # Actual normal RAG orchestration may read current values/corrections.
            from value_rag import fetch_value_rag
            with patch('value_rag.search_memories',return_value={'result':{'hits':[]}}),patch.dict('os.environ',{'VALUE_SCHEMA_V2_ENABLED':'1'}):
                result=fetch_value_rag(self.uid,'評価用テーマ')
                self.assertIn('topic_memories',result)

    def test_three_dialogues_and_random_article_id_exclusion(self):
        for slot,theme in enumerate(('野球','研究活動','ランダム'),1):
            news=None
            if slot==3:
                articles=self.store.news(self.uid,random_unused=True)
                self.assertTrue(articles);news=articles[0]
            item=prepare_dialogue(self.store,self.run,'T0',slot,theme,'質問する相手',news)
            with patch('dialogue_data_interface.fetch_dialogue_persona',return_value={'profile':{}}), \
                 patch('dialogue_generator.generate_dialogue_turn',return_value={'content':'発言\n全文'}):
                item=generate_dialogue(self.store,self.run,item)
            self.assertEqual(len(item['data']['messages']),6)
            data=copy.deepcopy(item['data'])
            data['ratings']={t:dict(conclusion=5,reason=None,likeness=4,comment='全文') for t in ('2','4','6')}
            self.store.save(self.eid,'T0','dialogue',slot,data,item,True)
            if news:
                for _ in range(5):
                    self.assertNotIn(news['news_id'],[n['news_id'] for n in self.store.news(self.uid,random_unused=True)])
        self.assertEqual(self.store.results(self.eid,kind='dialogue')[1],3)

    def test_checkpoint_counts_and_original_answer_cannot_be_rewritten(self):
        with self.assertRaises(ValueError):self.store.checkpoint(self.eid,'T1',2,{})
        self.store.checkpoint(self.eid,'T1',3,{})
        with patch('opinion_generator.generate_opinion_candidates',return_value=candidates()):
            item=prepare_news(self.store,self.run,'T0',1,self.news())
        data=copy.deepcopy(item['data'])
        data['actual']={'opinion_id':'1','opinion_text':'意見1','reason':'変更不可'}
        item=self.store.save(self.eid,'T0','news',1,data,item)
        data['actual']['reason']='後から変更'
        with self.assertRaises(ValueError):self.store.save(self.eid,'T0','news',1,data,item)


if __name__=='__main__':
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ExperimentPostgresTests))
    print(json.dumps({'suite':'experiment','tests':result.testsRun,'success':result.wasSuccessful()}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
