import unittest
from types import SimpleNamespace

import numpy as np

from src.recommender.engine import RecommendationEngine
from src.recommender.product import ProductModes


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


class AdaptiveRecommenderTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [
            {"game_id": "seen", "genres": ["race"], "source_tags": ["t1"]},
            {"game_id": "disliked", "genres": ["puzzles"], "source_tags": ["t2"]},
            {"game_id": "bridge", "genres": ["arcade"], "source_tags": ["t1", "unknown"]},
            {"game_id": "logic", "genres": ["puzzles"], "source_tags": ["t2"]},
            {"game_id": "missing"},
        ]
        self.features = [
            {"game_id": "seen", "semantic_embedding": [2, 0], "scores": {"skills.logic": .6}},
            {"game_id": "bridge", "semantic_embedding": [3, 0],
             "scores": {"skills.logic": .7, "paces.fast": .8, "spaces.city": .9},
             "unknowns": ["spaces.city"]},
            {"game_id": "disliked", "semantic_embedding": [0, 6]},
            {"game_id": "logic", "semantic_embedding": [0, 4]},
        ]
        self.engine = RecommendationEngine(
            self.catalog, self.features, source_tags={"t1": "тайминг", "t2": "логика"}
        )
        self.profile = {"genres": ["race"], "likes": ["seen"], "dislikes": ["disliked"]}

    def test_normalization_missing_values_and_contributions(self):
        for block in self.engine.blocks.values():
            values = block.matrix if isinstance(block.matrix, np.ndarray) else block.matrix.toarray()
            np.testing.assert_allclose(np.linalg.norm(values, axis=1), block.known, atol=1e-6)
        self.assertFalse(self.engine.blocks["spaces"].known.any())
        self.assertEqual(self.engine.blocks["source_tags"].names, ("t1", "t2"))
        rows = self.engine.rank_details(self.profile, set())
        self.assertEqual([row["game_id"] for row in rows], ["bridge", "missing", "logic"])
        for row in rows:
            self.assertAlmostEqual(row["score"], sum(part["value"] for part in row["contributions"]))
        source = next(part for part in rows[0]["contributions"] if part["block"] == "source_tags")
        self.assertEqual(source["feature"]["title"], "тайминг")
        self.assertTrue(any("«тайминг» +" in reason for reason in rows[0]["reasons"]))
        self.assertLess(rows[-1]["score"], 0)

    def test_reaction_count_changes_weight_without_counting_duplicates(self):
        first = self.engine.rank({"likes": ["seen"]}, {"logic"})[0]
        duplicate = self.engine.rank({"likes": ["seen", "seen", "unknown"]}, {"logic"})[0]
        varied = self.engine.rank({"likes": ["seen"], "dislikes": ["disliked"]}, {"logic"})[0]
        self.assertEqual(first, duplicate)
        self.assertEqual(first["game_id"], varied["game_id"])
        self.assertGreater(varied["score"], first["score"])

    def test_modes_use_resolved_labels_and_keep_session_feedback_local(self):
        options = self.engine.mode_options(["race"], {"seen"})
        self.assertIn({"value": "timing", "label": "Тайминг"}, options["mechanics"])
        self.assertFalse(options["spaces"])
        self.assertEqual(self.engine.rank(self.profile, set(), mode="mechanics",
                                          filters={"mechanics": "timing"})[0]["game_id"], "bridge")
        self.assertEqual(self.engine.rank(self.profile, set(), mode="skills",
                                          filters={"skills": "logic"})[0]["game_id"], "bridge")
        self.assertEqual(self.engine.rank(self.profile, set(), mode="spaces", filters={"spaces": "city"}), [])
        self.assertEqual(self.engine.rank(self.profile, set(), mode="context",
                                          filters={"mood": "dynamic"})[0]["game_id"], "bridge")
        self.assertEqual(self.engine.rank(self.profile, set(), mode="explore",
                                          filters={"genre": "arcade"})[0]["game_id"], "bridge")
        self.assertEqual(self.engine.rank(self.profile, set(), mode="explore", filters={"genre": "race"}), [])
        self.assertEqual(self.engine.rank(self.profile, {"bridge"}, mode="explore",
                                          filters={"genre": "arcade"}), [])
        adapter = ProductModes(self.engine, SimpleNamespace)
        selection = SimpleNamespace(kind="skills", filters={"skills": "logic"})
        self.assertEqual(adapter.options([], set(), selection)["skills"][0].value, "logic")
        general = self.engine.rank(self.profile, set())
        mood = SimpleNamespace(kind="context", filters={"mood": "dynamic"})
        self.assertEqual(adapter.rank(mood, self.profile, {"likes": ["bridge"]}, set()), [])
        self.assertEqual(self.engine.rank(self.profile, set()), general)

    def test_explicit_mood_and_pace_are_profiled_in_the_same_space(self):
        engine = RecommendationEngine(
            [{"game_id": "calm"}, {"game_id": "fast"}],
            [
                {"game_id": "calm", "scores": {"mood.calm": .8}},
                {"game_id": "fast", "scores": {"paces.fast": .7}},
            ],
        )
        self.assertEqual(engine.blocks["pace_mood"].names, ("mood.calm", "paces.fast"))
        self.assertEqual(engine.rank({}, set(), mode="context", filters={"mood": "calm"})[0]["game_id"], "calm")
