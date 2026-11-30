import copy
import json
import unittest
from unittest.mock import patch

import opinion_generator as generator
from opinion_structure import opinion_options, uses_axis, validate_generated


def axis_data():
    return {
        "generation_version": "axis_v2", "is_fallback": False,
        "main_issue": "AIの証明を人間が完全に理解していなくても解決と認めてよいと思いますか？", "left_label": "人の理解を重視", "right_label": "検証結果を重視",
        "axis_positions": list(range(1, 8)), "opinion_ids": [str(i) for i in range(1, 11)],
        "gradient_opinions": [f"主軸の意見{i}" for i in range(1, 8)],
        "alternative_perspectives": [{"perspective": f"視点{i}", "opinion": f"別の意見{i}"} for i in range(8, 11)],
        "self_check": {"natural_axis": True, "ordered": True, "distinct": True, "question_natural": True, "question_aligned": True},
    }


def fallback_data():
    data = axis_data()
    data.update(is_fallback=True, left_label="", right_label="", axis_positions=[])
    return data


class OpinionStructureTests(unittest.TestCase):
    def generate(self, replies):
        with patch.object(generator, "call_llm", side_effect=replies) as llm, patch.object(generator, "get_article_text", return_value="記事本文"):
            result = generator.generate_opinion_candidates({"title": "記事"})
        return result, llm

    def test_axis_generation_keeps_labels_positions_and_mapping(self):
        expected = axis_data()
        result, llm = self.generate([json.dumps(expected)])
        self.assertEqual(result, expected)
        self.assertEqual(llm.call_count, 1)
        self.assertTrue(uses_axis(result))
        options = opinion_options(result)
        self.assertEqual(len(options), 10)
        for position in range(1, 8):
            self.assertEqual(options[str(position)], result["gradient_opinions"][position - 1])
        self.assertEqual(options["10"], "別の意見10")

    def test_invalid_generation_falls_back_without_inventing_order(self):
        bad_cases = [None, [], {}, "invalid JSON"]
        for field, value in [("axis_positions", [7, 6, 5, 4, 3, 2, 1]),
                             ("left_label", ""), ("opinion_ids", list(range(1, 11))),
                             ("gradient_opinions", ["同じ意見"] * 7), ("self_check", {"ordered": False})]:
            data = axis_data()
            data[field] = value
            bad_cases.append(data)
        for bad in bad_cases:
            with self.subTest(bad=bad):
                result, llm = self.generate([json.dumps(bad), json.dumps(fallback_data())])
                self.assertTrue(result["is_fallback"])
                self.assertFalse(uses_axis(result))
                self.assertEqual(llm.call_count, 2)

    def test_no_axis_uses_direct_fallback(self):
        result, llm = self.generate([json.dumps(fallback_data())])
        self.assertTrue(result["is_fallback"])
        self.assertEqual(llm.call_count, 1)

    def test_noun_phrase_or_unaligned_question_triggers_regeneration(self):
        for question in ("限定販売かつ高価な季節限定フラペチーノの購入価値",
                         "AIによる数学的証明の受容可能性？", "新技術導入についてどう思いますか？"):
            bad = axis_data()
            bad["main_issue"] = question
            result, llm = self.generate([json.dumps(bad), json.dumps(fallback_data())])
            self.assertEqual(llm.call_count, 2)
            self.assertNotEqual(result["main_issue"], question)
        bad = axis_data()
        bad["self_check"]["question_aligned"] = False
        result, llm = self.generate([json.dumps(bad), json.dumps(fallback_data())])
        self.assertTrue(result["is_fallback"])
        self.assertEqual(llm.call_count, 2)

    def test_new_question_checks_do_not_change_saved_axis_eligibility(self):
        saved = axis_data()
        saved["main_issue"] = "AIによる数学的証明の受容可能性"
        del saved["self_check"]["question_natural"]
        del saved["self_check"]["question_aligned"]
        original = copy.deepcopy(saved)
        self.assertTrue(uses_axis(saved))
        with self.assertRaises(ValueError):
            validate_generated(saved, check_question=True)
        self.assertEqual(saved, original)

    def test_invalid_fallback_raises_instead_of_saving_broken_candidates(self):
        with self.assertRaises(RuntimeError):
            self.generate(["invalid", "invalid"])

    def test_old_data_never_becomes_axis_and_is_not_modified(self):
        old = axis_data()
        del old["generation_version"]
        before = copy.deepcopy(old)
        self.assertFalse(uses_axis(old))
        self.assertEqual(len(opinion_options(old)), 10)
        self.assertEqual(old, before)

    def test_prediction_uses_exact_candidate_text_for_axis_and_alternative(self):
        for candidate_data in (axis_data(), fallback_data()):
            for number in (1, 4, 7, 8, 10):
                with self.subTest(number=number, fallback=candidate_data["is_fallback"]):
                    with patch.object(generator, "fetch_value_rag", return_value={"topic_memories": [], "individual_values": [], "common_values": []}), patch.object(generator, "get_user", return_value=None), patch.object(generator, "call_llm", return_value=json.dumps({"predicted_opinion_id": number, "inferred_tendencies": [], "prediction_reason": "理由"})) as llm:
                        result = generator.predict_user_opinion("test", {"title": "記事"}, candidate_data)
                    self.assertEqual(result["predicted_opinion_text"], opinion_options(candidate_data)[str(number)])
                    self.assertEqual(result["predicted_opinion_id"], str(number))
                    self.assertIn(f"{number}. {result['predicted_opinion_text']}", llm.call_args.args[0])
                    expected = "independent" if candidate_data["is_fallback"] else "axis" if number <= 7 else "alternative"
                    self.assertEqual(result["predicted_location"]["kind"], expected)


if __name__ == "__main__":
    unittest.main()
