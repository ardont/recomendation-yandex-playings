import unittest

from src.recommender.engine import RecommendationEngine


class RecommenderTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [
            {"game_id": "a", "description": "Solve a maze by matching tiles", "genres": ["puzzles"]},
            {"game_id": "b", "description": "Race a car around the circuit", "genres": ["race"]},
            {"game_id": "c", "description": "Sort matching tiles in a maze", "genres": ["puzzles"]},
            {"game_id": "d", "description": "Race a car around the circuit", "genres": ["race"]},
        ]

    def test_cold_start_and_genre_prior(self):
        engine = RecommendationEngine(self.catalog)
        self.assertEqual([row["game_id"] for row in engine.rank({}, {"b"}, limit=2)], ["a", "c"])
        self.assertEqual(engine.rank({"genres": ["race"]}, set(), limit=1)[0]["game_id"], "b")
        self.assertEqual(engine.rank({}, set(), limit=0), [])
        self.assertEqual(RecommendationEngine([]).rank({}, set()), [])

    def test_feedback_and_exclusions_without_taxonomy(self):
        engine = RecommendationEngine(self.catalog)
        profile = {"genres": [], "likes": ["a", "missing"], "dislikes": ["b"]}
        ranked = engine.rank(profile, {"a", "b"})
        self.assertEqual([row["game_id"] for row in ranked], ["c", "d"])
        self.assertGreater(ranked[0]["score"], 0)
        self.assertLess(ranked[1]["score"], 0)
        self.assertTrue(any("TF-IDF" in reason for reason in ranked[0]["reasons"]))

    def test_feature_contract_and_missing_row_fallback(self):
        features = [
            {"game_id": "a", "scores": {"mechanics.matching": 0.7}},
            {"game_id": "c", "scores": {"mechanics.matching": 0.8}},
        ]
        profile = {"genres": [], "likes": ["a"], "dislikes": ["b"]}
        baseline = RecommendationEngine(self.catalog).rank(profile, {"a", "b"})
        enriched = RecommendationEngine(self.catalog, features).rank(profile, {"a", "b"})
        self.assertEqual(enriched[1], baseline[1])
        self.assertGreater(enriched[0]["score"], baseline[0]["score"])
        self.assertIn("Таксономия +0.200", enriched[0]["reasons"])
