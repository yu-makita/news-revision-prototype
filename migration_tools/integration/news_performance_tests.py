"""Isolated Postgres comparison: identical rows/logs and atomic failure behavior."""
from collections import Counter
from contextlib import nullcontext
from datetime import datetime
import json
from statistics import median
from time import perf_counter
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid
import psycopg
import database
from migration_tools.integration.runtime_tests import RuntimePostgresTests

BENCHMARK = {}


class NewsPresentationTests(unittest.TestCase):
    setUp = RuntimePostgresTests.setUp
    tearDown = RuntimePostgresTests.tearDown

    def news(self,count=9):
        return [dict(news_id=f'perf-news-{n}',title=f'原題{n}\n全文  ',category='科学',
                     source='テスト配信元',url=f'https://example.invalid/{n}') for n in range(count)]

    def snapshot(self):
        result={}
        for table in ('app.news_presentations','app.news_articles','app.news_sessions',
                      'private.migration_batches','private.migration_raw_rows'):
            # Fixed test identifiers and frozen DB now() allow byte-for-byte
            # comparisons including audit rows, hashes, ordinals and order.
            result[table]=self.conn.execute(f'SELECT row_to_json(t)::text FROM {table} t ORDER BY row_to_json(t)::text').fetchall()
        return result

    def run_save(self,pipelined):
        events=[]; n=0
        def fixed_uuid():
            nonlocal n
            n+=1
            return uuid.uuid5(uuid.NAMESPACE_URL,f'news-performance-{n}')
        fixed=SimpleNamespace(uuid4=fixed_uuid)
        clock=SimpleNamespace(now=lambda:datetime(2026,12,3,12,0,0))
        # Removing only the pipeline context reproduces the former synchronous
        # path. No separate reimplementation of the persistence logic.
        mode=nullcontext() if pipelined else patch.object(psycopg.Connection,'pipeline',lambda conn:nullcontext())
        with self.conn.transaction(force_rollback=True),mode,patch('postgres_storage.uuid',fixed), \
             patch('database.datetime',clock),patch('performance_metrics.emit',side_effect=events.append):
            started=perf_counter()
            database.save_news_history('P0001',self.news(),'perf-session')
            elapsed=perf_counter()-started
            saved=self.snapshot()
        return saved,events,elapsed

    def test_data_and_log_structure_volume_identical_to_synchronous_path(self):
        before=self.snapshot()
        old,old_events,_=self.run_save(False)
        new,new_events,_=self.run_save(True)
        self.assertEqual(old,new)
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(Counter(e['operation'] for e in old_events),Counter(e['operation'] for e in new_events))
        self.assertEqual([set(e) for e in old_events],[set(e) for e in new_events])
        self.assertEqual(len([e for e in new_events if e['operation']=='db.append']),9)
        self.assertEqual(len(new['app.news_presentations'])-len(before['app.news_presentations']),9)
        self.assertEqual(len(new['private.migration_batches'])-len(before['private.migration_batches']),9)
        self.assertEqual(len(new['private.migration_raw_rows'])-len(before['private.migration_raw_rows']),9)
        self.assertEqual(len(new['app.news_sessions'])-len(before['app.news_sessions']),1)

    def test_pipeline_sql_failure_rolls_back_every_row_and_retry_keeps_all_records(self):
        before=self.snapshot()
        insert=self.backend.insert
        def fail(conn,table,data,suffix=None):
            if table=='app.news_presentations' and data.get('news_id')=='perf-news-4':
                # Real server error inside pipeline, not merely a Python throw.
                conn.execute('SELECT 1/0')
            return insert(conn,table,data,suffix)
        for pipelined in (False,True):
            mode=nullcontext() if pipelined else patch.object(psycopg.Connection,'pipeline',lambda conn:nullcontext())
            with mode,patch.object(self.backend,'insert',side_effect=fail),self.assertRaises(psycopg.errors.DivisionByZero):
                database.save_news_history('P0001',self.news(),'perf-failure-session')
            self.assertEqual(self.snapshot(),before)
        database.save_news_history('P0001',self.news(),'perf-failure-session')
        after=self.snapshot()
        self.assertEqual(len(after['app.news_presentations'])-len(before['app.news_presentations']),9)
        database.save_news_history('P0001',self.news(),'perf-failure-session')
        self.assertEqual(self.snapshot(),after)
        with self.assertRaises(ValueError):
            database.save_news_history('P0001',[dict(self.news()[0],title='異なる内容')],'perf-failure-session')
        self.assertEqual(self.snapshot(),after)

    def test_local_timing_comparison(self):
        old=[];new=[]
        self.run_save(False);self.run_save(True)  # warm both paths
        for _ in range(3):
            old.append(self.run_save(False)[2]);new.append(self.run_save(True)[2])
        BENCHMARK.update(environment='isolated localhost PGlite; no external API or WAN',
                         rows=9,measurements=3,synchronous_median_seconds=round(median(old),6),
                         pipelined_median_seconds=round(median(new),6))


if __name__=='__main__':
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(NewsPresentationTests))
    print(json.dumps({'suite':'news_performance','tests':result.testsRun,'success':result.wasSuccessful(),'benchmark':BENCHMARK}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
