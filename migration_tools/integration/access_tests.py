"""Authentication and actual SQL scoping on the isolated local database."""
import io
import json
import unittest
import uuid
from unittest.mock import patch

import access_control as access
import database
from participant_auth import authenticate, set_login_code
from postgres_storage import PostgresDatabase, _connection
from .runtime_tests import local_connection


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.conn = local_connection()
        self.outer = self.conn.transaction(force_rollback=True)
        self.outer.__enter__()
        self.token = _connection.set(self.conn)
        self.backend = PostgresDatabase(local_connection)
        self.guard = patch.object(database, "get_spreadsheet", return_value=self.backend)
        self.guard.start()
        for uid in ("P880011", "P880012"):
            database.save_user(uid, {"occupation": "変更前", "speech_style_id": "neutral"})

    def tearDown(self):
        self.guard.stop()
        _connection.reset(self.token)
        self.outer.__exit__(None, None, None)
        self.conn.close()

    def test_login_code_and_persistent_lockout(self):
        set_login_code(self.backend, "P880011", "test-code-123456")
        self.assertTrue(authenticate("P880011", "test-code-123456"))
        self.assertFalse(authenticate("P880012", "test-code-123456"))
        for _ in range(5):
            self.assertFalse(authenticate("P880011", "wrong"))
        self.assertFalse(authenticate("P880011", "test-code-123456"))
        self.conn.execute("UPDATE private.participant_credentials SET locked_until=now()-interval '1 second' WHERE user_id=%s", ("P880011",))
        self.assertTrue(authenticate("P880011", "test-code-123456"))

    def test_registration_saves_credential_atomically(self):
        uid = database.register_user({"speech_style_id": "polite"}, "access-fixture-request", access_code="new-user-code-123")
        self.assertTrue(authenticate(uid, "new-user-code-123"))
        self.assertEqual(database.get_user(uid)["speech_style_id"], "polite")
        before = self.conn.execute("SELECT count(*) FROM app.participants").fetchone()[0]
        with self.assertRaises(ValueError):
            database.register_user({}, "invalid-access-request", access_code="short")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM app.participants").fetchone()[0], before)

    def test_filtered_profile_update_uses_actor_not_global_row_position(self):
        with patch.object(access, "in_web_session", return_value=True), patch.object(access, "actor", return_value="P880012"):
            rows = self.backend.records("users")
            self.assertEqual([row["user_id"] for row in rows], ["P880012"])
            profile = database.get_user("P880012")
            profile["occupation"] = "本人だけ変更"
            self.assertTrue(database.update_user("P880012", profile))
            with self.assertRaises(PermissionError):
                self.backend.records("users", "P880011")
        self.assertEqual(database.get_user("P880012")["occupation"], "本人だけ変更")
        self.assertEqual(database.get_user("P880011")["occupation"], "変更前")

    def test_shared_persona_is_revocable_and_does_not_allow_profile_edits(self):
        grant = uuid.uuid4()
        self.conn.execute("""INSERT INTO app.avatar_sharing_grants(grant_id,owner_user_id,viewer_user_id,scope,granted_at)
            VALUES(%s,'P880011','P880012','{"dialogue":true}',now())""", (grant,))
        with patch.object(access, "in_web_session", return_value=True), patch.object(access, "actor", return_value="P880012"):
            self.assertEqual(access.shared_partner_ids("P880012"), ["P880011"])
            with access.persona_access("P880011"):
                self.assertIsNotNone(database.get_user("P880011"))
                with self.assertRaises(PermissionError):
                    self.backend.save_speech_style("P880011", "polite")
            self.conn.execute("UPDATE app.avatar_sharing_grants SET revoked_at=now() WHERE grant_id=%s", (grant,))
            with self.assertRaises(PermissionError):
                with access.persona_access("P880011"):
                    pass


if __name__ == "__main__":
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(AccessTests))
    if not result.wasSuccessful():
        print(stream.getvalue())
    print(json.dumps({"runtime_tests": result.testsRun, "failures": len(result.failures), "errors": len(result.errors), "local_only": True}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
