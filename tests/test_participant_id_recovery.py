from contextlib import ExitStack
from pathlib import Path
import unittest
from unittest.mock import MagicMock,patch
from streamlit.testing.v1 import AppTest
from participant_id_recovery import RecoveryResult,recover_participant_id


class RecoveryBoundaryTests(unittest.TestCase):
    def backend(self,matches=()):
        backend=MagicMock()
        conn=backend.connection.return_value.__enter__.return_value
        conn.execute.return_value.fetchall.return_value=list(matches)
        return backend,conn

    def test_invalid_input_does_not_connect(self):
        for name,age in [('',30),('  ',30),('氏名',None),('氏名',True),('氏名','30'),('氏名',131),('x'*81,30)]:
            backend,_=self.backend()
            self.assertEqual(recover_participant_id(name,age,backend=backend).status,'invalid')
            backend.connection.assert_not_called()

    def test_unique_exact_match_returns_one_id_only(self):
        backend,conn=self.backend(matches=[('P0042',)])
        self.assertEqual(recover_participant_id(' 氏名 ',32,backend=backend),RecoveryResult('matched','P0042'))
        query,params=conn.execute.call_args_list[-1].args
        self.assertIn('LIMIT 2',query)
        self.assertIn('ELSE NULL',query)
        self.assertEqual(params,('氏名',32))
        self.assertNotIn('氏名',query)  # Parameters, never string-interpolated SQL.
        self.assertNotIn('*',query)

    def test_no_match_and_ambiguous_match_have_same_public_result(self):
        for matches in ([],[('P1',),('P2',)]):
            backend,_=self.backend(matches=matches)
            self.assertEqual(recover_participant_id('氏名',32,backend=backend),RecoveryResult('not_found'))

    def test_repeated_queries_use_only_the_profile_select_without_rate_limit_storage(self):
        backend,conn=self.backend(matches=[('P0042',)])
        for _ in range(12):
            self.assertEqual(recover_participant_id('氏名',32,backend=backend),RecoveryResult('matched','P0042'))
        self.assertEqual(conn.execute.call_count,12)
        backend.transaction.assert_not_called()
        for call in conn.execute.call_args_list:
            query=call.args[0]
            self.assertTrue(query.lstrip().startswith('SELECT user_id FROM app.participants'))
            self.assertNotIn('participant_id_recovery_limit',query)

    def test_profile_connection_failure_is_generic(self):
        backend,conn=self.backend()
        conn.execute.side_effect=RuntimeError('private connection string')
        self.assertEqual(recover_participant_id('氏名',32,backend=backend),RecoveryResult('unavailable'))

    def test_authenticated_user_does_not_gain_anonymous_profile_access(self):
        backend,_=self.backend()
        with patch('access_control.actor',return_value='P1'),self.assertRaises(PermissionError):
            recover_participant_id('氏名',32,backend=backend)
        backend.connection.assert_not_called()


class RecoveryUITests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack(); self.addCleanup(self.stack.close)
        for name in ('runtime_settings.bootstrap_streamlit','runtime_settings.validate_public_configuration',
                     'participant_auth.render_admin_access','participant_ui.render_mode_switch'):
            self.stack.enter_context(patch(name))
        self.lookup=self.stack.enter_context(patch('pages.participant_id_recovery_page.recover_participant_id',
                                                return_value=RecoveryResult('matched','P0042')))

    def app(self):
        app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'app.py'),default_timeout=30).run()
        self.click(app,'参加者IDをお忘れの場合')
        return app

    def click(self,app,label):
        next(b for b in app.button if b.label==label).click().run()
        self.assertFalse(app.exception)

    def submit(self,app,name='氏名',age=32):
        app.text_input(key='id_recovery_name').set_value(name)
        if age is not None:app.number_input(key='id_recovery_age').set_value(age)
        self.click(app,'参加者IDを確認する')

    def test_success_dynamic_id_no_login_and_return_clears_recovery_data(self):
        app=self.app()
        self.submit(app)
        self.lookup.assert_called_once_with('氏名',32)
        self.assertTrue(any('**P0042**' in m.value for m in app.markdown))
        self.assertTrue(any('登録情報が確認' in s.value for s in app.success))
        self.assertNotIn('_authenticated_user_id',app.session_state)
        self.assertNotIn('_admin_authenticated',app.session_state)
        self.assertNotIn('id_recovery_name',app.session_state)
        app.run(); self.lookup.assert_called_once()
        self.click(app,'ログイン画面に戻る')
        self.assertEqual(app.text_input[0].label,'参加者ID')
        self.assertNotIn('participant_id_recovery_result',app.session_state)
        self.assertNotIn('participant_id_recovery_mode',app.session_state)

    def test_missing_name_or_age_never_calls_lookup(self):
        for name,age in [('',None),('  ',32),('氏名',None)]:
            app=self.app();self.submit(app,name,age)
            self.lookup.assert_not_called()
            self.assertTrue(app.warning)
            self.assertFalse(app.success)

    def test_failure_generic_contact_message_and_no_id_list(self):
        self.lookup.return_value=RecoveryResult('not_found')
        app=self.app();self.submit(app)
        self.assertTrue(any('一致する登録情報を確認できませんでした' in w.value for w in app.warning))
        self.assertTrue(any('研究管理者' in c.value for c in app.caption))
        self.assertFalse(app.success)
        self.assertFalse(any('P0042' in m.value for m in app.markdown))
        self.assertEqual(app.text_input(key='id_recovery_name').value,'')
        self.assertIsNone(app.number_input(key='id_recovery_age').value)

    def test_unavailable_does_not_disclose_id(self):
        self.lookup.return_value=RecoveryResult('unavailable')
        app=self.app();self.submit(app)
        self.assertTrue(app.warning)
        self.assertFalse(app.success)
        self.assertNotIn('_authenticated_user_id',app.session_state)

    def test_more_than_five_failures_can_be_retried_immediately(self):
        self.lookup.side_effect=[RecoveryResult('not_found')]*6+[RecoveryResult('matched','P0042')]
        app=self.app()
        for _ in range(6):
            self.submit(app)
            self.assertFalse(any('上限' in w.value or '15分' in w.value for w in app.warning))
        self.submit(app)
        self.assertEqual(self.lookup.call_count,7)
        self.assertTrue(app.success)
        self.assertTrue(any('**P0042**' in m.value for m in app.markdown))


if __name__=='__main__':unittest.main()
