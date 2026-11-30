"""Actual PostgreSQL protocol tests against the isolated local fixture only."""
import unittest
import io
import json
from unittest.mock import patch

import database
from postgres_storage import PostgresDatabase, _connection
from .runtime_tests import local_connection


class SpeechPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.conn = local_connection()
        self.outer = self.conn.transaction(force_rollback=True)
        self.outer.__enter__()
        self.token = _connection.set(self.conn)
        self.backend = PostgresDatabase(local_connection)
        self.guard = patch.object(database, "get_spreadsheet", return_value=self.backend)
        self.guard.start()

    def tearDown(self):
        self.guard.stop()
        _connection.reset(self.token)
        self.outer.__exit__(None, None, None)
        self.conn.close()

    def test_round_trip_profile_update_and_user_isolation(self):
        for uid in ("P880001", "P880002"):
            database.save_user(uid, {"interests": ["科学"], "speech_style_id": "neutral"})
        profile = database.get_user("P880001")
        profile["speech_style_id"] = "dialect"
        self.assertTrue(database.update_user("P880001", profile))
        # New accessors read persisted SQL rows rather than session/global state.
        with patch.object(database, "get_spreadsheet", return_value=PostgresDatabase(local_connection)):
            self.assertEqual(database.get_user("P880001")["speech_style_id"], "dialect")
            self.assertEqual(database.get_speech_style("P880001")["preset_id"], "dialect")
            self.assertEqual(database.get_user("P880002")["speech_style_id"], "neutral")
        self.assertEqual(database.get_user("P880001")["interests"], ["科学"])

    def test_legacy_user_without_settings_defaults_to_neutral(self):
        # Existing participant IDs come from the unmodified migration fixture.
        with self.backend.connection() as conn:
            uid = conn.execute("SELECT user_id FROM app.participants ORDER BY user_id LIMIT 1").fetchone()[0]
        self.assertEqual(database.get_speech_style(uid)["preset_id"], "neutral")

    def test_invalid_style_rolls_back_registration(self):
        with self.assertRaises(ValueError):
            database.save_user("P880003", {"speech_style_id": "invalid"})
        self.assertIsNone(database.get_user("P880003"))

    def test_invalid_update_rolls_back_profile(self):
        database.save_user("P880004", {"occupation": "元の職業", "speech_style_id": "polite"})
        profile = database.get_user("P880004")
        profile.update(occupation="変更した職業", speech_style_id="invalid")
        with self.assertRaises(ValueError):
            database.update_user("P880004", profile)
        self.assertEqual(database.get_user("P880004")["occupation"], "元の職業")
        self.assertEqual(database.get_user("P880004")["speech_style_id"], "polite")

    def test_missing_table_keeps_old_user_reads_and_transaction_usable(self):
        self.conn.execute("ALTER TABLE app.speech_style_profiles RENAME TO speech_style_profiles_not_yet_installed")
        self.assertEqual(self.backend.get_speech_style("P0001")["preset_id"], "neutral")
        self.assertEqual(self.conn.execute("SELECT 1").fetchone(), (1,))

    def test_future_profile_fields_are_preserved_on_preset_change(self):
        database.save_user("P880005", {"speech_style_id": "neutral"})
        self.conn.execute("UPDATE app.speech_style_profiles SET profile=profile || %s::jsonb WHERE user_id=%s",
                          (json.dumps({"future_profile": {"source": "explicit_fixture"}}), "P880005"))
        self.backend.save_speech_style("P880005", "feminine")
        profile = self.backend.get_speech_style("P880005")
        self.assertEqual(profile["preset_id"], "feminine")
        self.assertEqual(profile["future_profile"], {"source": "explicit_fixture"})


if __name__ == "__main__":
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(SpeechPersistenceTests))
    if not result.wasSuccessful():
        print(stream.getvalue())
    print(json.dumps({"runtime_tests": result.testsRun, "failures": len(result.failures), "errors": len(result.errors), "local_only": True}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
