"""Additive basic profiles against the isolated PostgreSQL fixture."""
import io
import json
import unittest
from unittest.mock import patch

import access_control as access
import database
from .speech_tests import SpeechPersistenceTests


class ProfilePersistenceTests(SpeechPersistenceTests):
    def test_register_edit_read_keeps_ids_style_and_big_five(self):
        profile = {"display_name": "田中 太郎", "age": 32, "affiliation": "製造部", "position": "主任",
                   "speech_style_id": "polite", "big5": {"extraversion": 55}, "interests": ["科学"]}
        uid = database.register_user(profile, "profile-registration-fixture")
        actual = database.get_user(uid)
        for field in ("display_name", "age", "affiliation", "position", "speech_style_id"):
            self.assertEqual(actual[field], profile[field])
        actual.update(display_name="田中 新表示名", position="課長")
        self.assertTrue(database.update_user(uid, actual))
        reloaded = database.get_user(uid)
        self.assertEqual(reloaded["display_name"], "田中 新表示名")
        self.assertEqual(reloaded["position"], "課長")
        self.assertEqual(reloaded["big5"]["extraversion"], 55)
        self.assertEqual(reloaded["speech_style_id"], "polite")
        self.assertTrue(database.user_exists(uid.lower()))

    def test_old_user_empty_fields_can_login_and_add_details(self):
        database.save_user("P880101", {})
        current = database.get_user("P880101")
        self.assertTrue(database.user_exists("P880101"))
        self.assertEqual((current["display_name"], current["affiliation"], current["position"]), ("", "", ""))
        current.update(display_name="旧ユーザー", affiliation="大学", position="学生", age=None)
        self.assertTrue(database.update_user("P880101", current))
        self.assertEqual(database.get_user("P880101")["display_name"], "旧ユーザー")

    def test_partner_directory_has_names_but_keeps_ids_and_rejects_other_edits(self):
        import dialogue_data_interface as interface
        for uid in ("P880102", "P880103"):
            database.save_user(uid, {"display_name": "同じ名前", "age": 26, "position": "大学院生"})
        with patch.object(access, "in_web_session", return_value=True), patch.object(access, "actor", return_value="P880102"):
            partners = interface.get_available_partner_users("P880102")
            other = next(row for row in partners if row["user_id"] == "P880103")
            self.assertEqual(other, {"user_id": "P880103", "label": "同じ名前｜26歳｜大学院生（P880103）"})
            self.assertNotIn("P880102", [row["user_id"] for row in partners])
            self.backend.save_basic_profile("P880102", {"display_name": "自分の名前"})
            with access.persona_access("P880103"):
                with self.assertRaises(PermissionError):
                    self.backend.save_basic_profile("P880103", {"display_name": "他人の名前を変更"})
        self.assertEqual(database.get_user("P880103")["display_name"], "同じ名前")

    def test_name_change_does_not_change_correction_evidence(self):
        from value_models import correction_record
        from value_store import ValueStore
        database.save_user("P880104", {"display_name": "変更前"})
        store = ValueStore(self.backend)
        root = correction_record(user_id="P880104", correction_id="profile-evidence", source_type="dialogue", session_id="profile-session",
            context_title="話題", context_text="文脈", original_ai_text="元の発言", user_corrected_text="元からある訂正",
            final_type="style", input_kind="instruction")
        store.stage("correction_evidence", root)
        before = store.rows("correction_evidence", "P880104")
        self.backend.save_basic_profile("P880104", {"display_name": "変更後"})
        self.assertEqual(store.rows("correction_evidence", "P880104"), before)

    def test_invalid_profile_rolls_back_legacy_updates(self):
        database.save_user("P880105", {"display_name": "元の名前", "age": 25})
        current = database.get_user("P880105")
        current.update(age=30, display_name="長" * 81)
        with self.assertRaises(ValueError):
            database.update_user("P880105", current)
        self.assertEqual(database.get_user("P880105")["age"], 25)
        self.assertEqual(database.get_user("P880105")["display_name"], "元の名前")


if __name__ == "__main__":
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ProfilePersistenceTests))
    if not result.wasSuccessful():
        print(stream.getvalue())
    print(json.dumps({"runtime_tests": result.testsRun, "failures": len(result.failures), "errors": len(result.errors), "local_only": True}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
