"""Profile recovery SQL exercised only against the marked local fixture."""
import json
import unittest
from unittest.mock import patch
from migration_tools.integration.runtime_tests import RuntimePostgresTests
from participant_id_recovery import recover_participant_id,RecoveryResult


class RecoveryPostgresTests(unittest.TestCase):
    setUp = RuntimePostgresTests.setUp
    tearDown = RuntimePostgresTests.tearDown

    def seed(self):
        ids = [row[0] for row in self.conn.execute('SELECT user_id FROM app.participants ORDER BY user_id LIMIT 4').fetchall()]
        self.assertEqual(len(ids),4)
        for uid,name,age in [(ids[0],'一意確認','032'),(ids[1],'重複確認','32'),
                             (ids[2],'年齢未登録',None),(ids[3],'年齢ゼロ','0')]:
            self.conn.execute('UPDATE app.participants SET display_name=%s,age=%s WHERE user_id=%s',(name,age,uid))
        return ids

    def test_exact_unique_age_normalization_missing_age_and_zero(self):
        ids=self.seed()
        self.assertEqual(recover_participant_id(' 一意確認 ',32,backend=self.backend),RecoveryResult('matched',ids[0]))
        self.assertEqual(recover_participant_id('一意',32,backend=self.backend),RecoveryResult('not_found'))
        self.assertEqual(recover_participant_id('年齢未登録',32,backend=self.backend),RecoveryResult('not_found'))
        self.assertEqual(recover_participant_id('一意確認',31,backend=self.backend),RecoveryResult('not_found'))
        self.assertEqual(recover_participant_id('年齢ゼロ',0,backend=self.backend),RecoveryResult('matched',ids[3]))

    def test_duplicates_and_sql_wildcards_do_not_disclose_id(self):
        ids=self.seed()
        self.conn.execute('UPDATE app.participants SET display_name=%s WHERE user_id=%s',('重複確認',ids[0]))
        for name in ['重複確認',"' OR true --",'%','_']:
            self.assertEqual(recover_participant_id(name,32,backend=self.backend),RecoveryResult('not_found'))

    def test_repeated_queries_without_waiting_across_instances(self):
        self.seed()
        from postgres_storage import PostgresDatabase
        from migration_tools.integration.runtime_tests import local_connection
        for _ in range(12):
            self.assertEqual(recover_participant_id('一致なし',32,backend=PostgresDatabase(local_connection)).status,'not_found')
        self.assertEqual(recover_participant_id('一意確認',32,backend=self.backend).status,'matched')

    def test_existing_limit_table_is_not_read_or_modified(self):
        self.seed()
        # Run both with historical 008 present and with it absent. No DROP or
        # production connection is used, and fixtures roll back every change.
        exists=self.conn.execute("SELECT to_regclass('private.participant_id_recovery_limit')").fetchone()[0]
        if exists:
            self.conn.execute('UPDATE private.participant_id_recovery_limit SET attempts=999999')
            counter=self.conn.execute('SELECT * FROM private.participant_id_recovery_limit').fetchall()
        before=self.conn.execute('SELECT row_to_json(p)::text FROM app.participants p ORDER BY user_id').fetchall()
        self.assertEqual(recover_participant_id('一意確認',32,backend=self.backend).status,'matched')
        self.assertEqual(self.conn.execute('SELECT row_to_json(p)::text FROM app.participants p ORDER BY user_id').fetchall(),before)
        if exists:
            self.assertEqual(self.conn.execute('SELECT * FROM private.participant_id_recovery_limit').fetchall(),counter)


if __name__=='__main__':
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(RecoveryPostgresTests))
    print(json.dumps({'suite':'participant_id_recovery','tests':result.testsRun,'success':result.wasSuccessful()}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
