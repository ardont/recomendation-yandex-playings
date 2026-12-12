import unittest
from math import log2

from scripts.evaluate_active_learning import extended_protocol, validate_benchmark
from src.recommender.engine import RecommendationEngine
from src.recommender.exploration import Explorer, STRATEGIES
from src.recommender.metrics import CatalogMeasures


class ExplorationTests(unittest.TestCase):
    def setUp(self):
        class KnownEngine(RecommendationEngine):
            def rank(self, profile, excluded_ids, limit=5):
                scores = {"anchor": 1.0, "near": 0.8, "bridge": 0.6, "excluded": 0.05, "negative": -0.3}
                return [{"game_id": game_id, "score": score} for game_id, score in scores.items()
                        if game_id not in excluded_ids][:limit]

        catalog = [
            {"game_id": "anchor", "genres": ["race"], "source_tags": ["control"]},
            {"game_id": "near", "genres": ["race"], "source_tags": ["control"]},
            {"game_id": "bridge", "genres": ["arcade"], "source_tags": ["control"]},
            {"game_id": "excluded", "genres": ["strategy"], "source_tags": ["other"]},
            {"game_id": "negative"},
        ]
        features = [
            {"game_id": "anchor", "scores": {"actions.driving": .6}, "semantic_embedding": [1, 0]},
            {"game_id": "near", "scores": {"actions.driving": .6}, "semantic_embedding": [1, 0]},
            {"game_id": "bridge", "scores": {"skills.timing": .8}, "semantic_embedding": [1, 0]},
        ]
        self.engine = KnownEngine(catalog, features)
        self.measures = CatalogMeasures(self.engine, catalog, features)
        self.profile = {"genres": ["race"], "likes": ["anchor"], "dislikes": []}

    def test_strategies_use_same_guard_and_exclude_reacted_games(self):
        candidates = self.engine.game_ids
        results = {kind: Explorer(self.engine, self.measures, seed=11).choose(self.profile, candidates, [], kind)
                   for kind in STRATEGIES}
        self.assertEqual(results["exploitation"].game_id, "near")
        self.assertEqual(results["diversity"].game_id, "bridge")
        self.assertEqual(results["uncertainty"].game_id, "bridge")
        self.assertGreater(results["uncertainty"].mode_value, 0)
        self.assertNotIn("skills", results["uncertainty"].committee)
        self.assertTrue(all(choice.gated_candidates == 2 and choice.score >= choice.relevance_floor
                            for choice in results.values()))
        replay = Explorer(self.engine, self.measures, seed=11).choose(self.profile, candidates, [], "random")
        self.assertEqual(replay, results["random"])
        self.assertIsNone(
            Explorer(self.engine, self.measures).choose(self.profile, ["negative"], [], "random")
        )

    def test_relevance_diversity_and_characteristic_metrics(self):
        ranking = ["near", "bridge", "excluded", "negative"]
        result = self.measures.metrics(ranking, ranking, {"bridge": 2, "negative": 1}, ["race"], ["anchor"], k=2)
        self.assertEqual((result["precision_at_5"], result["recall_at_5"], result["mrr"]), (.5, .5, .5))
        self.assertAlmostEqual(result["ndcg_at_5"], (3 / log2(3)) / (3 + 1 / log2(3)))
        self.assertEqual(result["relevant_cross_genre"], 1)
        self.assertEqual(result["known_characteristics_share"], .5)
        self.assertEqual(result["new_characteristics_share"], .5)
        self.assertAlmostEqual(result["intra_list_diversity"], 1 / 3)
        self.assertIsNone(self.measures.distance("negative", "bridge"))

    def test_benchmark_rejects_overlapping_query_and_holdout(self):
        catalog = [{"game_id": str(i)} for i in range(15)]
        protocol = {"query": list(map(str, range(10))), "holdout": list(map(str, range(9, 15)))}
        with self.assertRaisesRegex(ValueError, "непересекающихся"):
            validate_benchmark(catalog, protocol, 10)

    def test_extended_protocol_limits_queries_to_annotated_games(self):
        ids = [str(i) for i in range(17)]
        catalog = [{"game_id": game_id, "genres": ["race"]} for game_id in ids]
        protocol = {
            "benchmark_id": "extended-fixture",
            "splits": {"feedback": ids[:6], "development": ids[6:12], "holdout": ids[12:]},
            "profiles": [{
                "id": f"profile-{i}",
                "genres": ["race"],
                "reference_genres": ["race"],
                "feedback": [{"game_id": game_id, "reaction": "like" if game_id != "1" else "dislike"}
                             for game_id in ids[:5]],
                "relevant": {"development": {"8": "match"}, "holdout": {"13": "match"}},
            } for i in range(3)],
        }
        result = extended_protocol(catalog, protocol, 10)
        self.assertEqual(validate_benchmark(catalog, result, 10), ids[12:])
        profile = result["profiles"][0]
        self.assertNotIn("5", profile["query"])
        self.assertEqual(profile["fixed_feedback"], ids[:5] + ids[6:11])
        self.assertEqual(set(profile["query_likes"]), {"0", "2", "3", "4", "8"})
        self.assertEqual(profile["holdout_relevance"], {"13": 1})
