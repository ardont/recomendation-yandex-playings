import copy
import unittest

from scripts.evaluate import apply_feedback, validate_protocol


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [{"game_id": str(i), "genres": ["puzzles"]} for i in range(15)]
        self.protocol = {
            "splits": {
                "feedback": ["0", "1", "2", "3", "4"],
                "development": ["9", "8", "7", "6", "5"],
                "holdout": ["10", "11", "12", "13", "14"],
            },
            "profiles": [copy.deepcopy({
                "id": f"profile-{i}", "genres": [], "reference_genres": ["puzzles"],
                "feedback": [
                    {"game_id": str(j), "reaction": "like" if j % 2 == 0 else "dislike"} for j in range(5)
                ],
                "relevant": {"development": {"7": "good"}, "holdout": {"12": "good"}},
            }) for i in range(3)],
        }

    def test_catalog_order_and_fixed_feedback_prefix(self):
        candidates = validate_protocol(self.catalog, self.protocol)
        self.assertEqual(candidates["development"], ["5", "6", "7", "8", "9"])
        first = self.protocol["profiles"][0]
        self.assertEqual(apply_feedback(first, 3), {"genres": [], "likes": ["0", "2"], "dislikes": ["1"]})

    def test_holdout_leakage_is_rejected(self):
        first = self.protocol["profiles"][0]
        first["feedback"][0]["game_id"] = "12"
        with self.assertRaisesRegex(ValueError, "реакции"):
            validate_protocol(self.catalog, self.protocol)
        first["feedback"][0]["game_id"] = "0"
        first["relevant"]["development"]["12"] = "mistaken"
        with self.assertRaisesRegex(ValueError, "релевантность development"):
            validate_protocol(self.catalog, self.protocol)
        self.protocol["splits"]["development"][0] = "12"
        with self.assertRaisesRegex(ValueError, "непересекающиеся"):
            validate_protocol(self.catalog, self.protocol)
