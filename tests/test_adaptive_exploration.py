import unittest
from copy import deepcopy

from scripts.evaluate_adaptive_exploration import development_protocols
from src.recommender.adaptive_exploration import AdaptiveParameters, ObjectiveExplorer
from src.recommender.engine import RecommendationEngine
from src.recommender.metrics import CatalogMeasures


class AdaptiveExplorationTests(unittest.TestCase):
    def test_phase_changes_with_feedback_diversity_and_uncertainty(self):
        parameters = AdaptiveParameters((.50, .25, .25), 3, .50, .22, .40)
        for inputs, expected in (
            ((1, .10, .35), "diversity"), ((3, .70, .35), "relevance"),
            ((4, .60, .35), "uncertainty"), ((9, .60, .10), "relevance"),
        ):
            phase, weights = parameters.for_state(*inputs)
            self.assertEqual(phase, expected)
            self.assertAlmostEqual(sum(weights), 1)
            self.assertGreater(weights[("relevance", "diversity", "uncertainty").index(phase)], .40)

    def test_relevance_gate_precedes_adaptive_objectives(self):
        class KnownEngine(RecommendationEngine):
            def rank(self, profile, excluded_ids, limit=5):
                scores = {"anchor": 1, "near": .7, "candidate": .5, "far": .1, "negative": -.1}
                return [{"game_id": game_id, "score": score} for game_id, score in scores.items()
                        if game_id not in excluded_ids][:limit]

        catalog = [{"game_id": key, "genres": [genre]} for key, genre in
                   (("anchor", "race"), ("near", "race"), ("candidate", "puzzles"),
                    ("far", "strategy"), ("negative", "strategy"))]
        model = KnownEngine(catalog)
        parameters = AdaptiveParameters((0, 1, 0), 3, .50, .22, .40)
        profile = {"genres": ["race"], "likes": ["anchor"], "dislikes": []}
        measures = CatalogMeasures(model, catalog, [])
        choice = ObjectiveExplorer(model, measures, parameters).choose(profile, model.game_ids, [])
        self.assertEqual((choice.game_id, choice.gated_candidates, choice.phase), ("candidate", 2, "diversity"))
        self.assertGreaterEqual(choice.score, choice.relevance_floor)
        self.assertIsNone(ObjectiveExplorer(model, measures, parameters).choose(profile, ["negative"], []))

    def test_tuning_rotations_are_invariant_to_holdout_labels(self):
        feedback = [f"f{i}" for i in range(5)]
        development = [f"d{i}" for i in range(10)]
        holdout = [f"h{i}" for i in range(5)]
        catalog = [{"game_id": game_id, "genres": ["race"]} for game_id in feedback+development+holdout]
        benchmark = {
            "splits": {"feedback": feedback, "development": development, "holdout": holdout},
            "profiles": [{
                "id": str(i), "genres": [], "reference_genres": ["race"],
                "feedback": [{"game_id": value, "reaction": "like" if k == 0 else "dislike"}
                             for k, value in enumerate(feedback)],
                "relevant": {"development": dict.fromkeys(development, "match"), "holdout": {"h0": "match"}},
            } for i in range(3)],
        }
        settings = {"development_split_salt": "test"}
        adjusted = deepcopy(benchmark)
        adjusted["profiles"][0]["relevant"]["holdout"] = {"h1": "different"}
        folds = development_protocols(catalog, benchmark, settings)
        self.assertEqual(folds, development_protocols(catalog, adjusted, settings))
        for fold in folds:
            self.assertFalse(set(fold["evaluation_ids"]).intersection(holdout))
            for profile in fold["profiles"]:
                self.assertFalse(set(fold["evaluation_ids"]).intersection(profile["query"]))
                self.assertFalse(set(profile["query"]).intersection(holdout))
