import json
import unittest
from dataclasses import asdict
from pathlib import Path

from scripts.evaluate_carousels import BUDGET, flatten, metrics
from src.recommender.carousel_discovery import advance, discover_candidates, promotion_check
from src.recommender.carousel_exploration import (
    STRATEGIES, STAGE5_PARAMETERS, ExplorationCarouselRanker, exploration_definitions,
)
from src.recommender.carousels import CarouselRanker
from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json, read_jsonl
from src.recommender.metrics import CatalogMeasures


ROOT = Path(__file__).resolve().parents[1]


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        genres = ("puzzles", "casual", "puzzles", "simulation")
        self.catalog = [
            {"game_id": f"game-{i}", "title": f"Игра {i}", "genres": [genre],
             "source_tags": ["логика", "наблюдение", "улики"]}
            for i, genre in enumerate(genres)
        ]
        self.engine = RecommendationEngine(self.catalog)
        self.ranker = CarouselRanker(self.engine)
        self.pair = ("tag:логика", "tag:наблюдение")

    def proposals(self, **kwargs):
        return discover_candidates(self.ranker, self.engine.game_ids, **kwargs)

    def test_support_overlap_and_personal_history(self):
        self.assertEqual(self.proposals(), [])
        self.assertEqual(self.proposals(aggregate_support={self.pair: 4}), [])
        self.assertEqual(discover_candidates(self.ranker, self.engine.game_ids[:3], synthetic_demo=True), [])
        entries = self.proposals(private_likes=["game-0"])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].source, "private_candidate")
        self.assertEqual(advance(entries[0], approved=True), entries[0])
        self.assertNotIn("game-0", json.dumps(asdict(entries[0])))
        reported = self.proposals(aggregate_support={self.pair: 5})
        self.assertEqual(reported, self.proposals(aggregate_support={self.pair: 5}, private_likes=["game-0"]))
        self.assertEqual(reported[0].definition.feed_id, entries[0].definition.feed_id)
        self.assertIsNone(CarouselRanker(self.engine, [entries[0].definition]).rank_feed(
            entries[0].definition.feed_id, {}, {}, [],
        ))

    def test_promotion_gates_and_immutable_theme(self):
        candidate, = self.proposals(aggregate_support={self.pair: 5})
        self.assertEqual(advance(candidate), candidate)
        experimental = advance(candidate, approved=True)
        self.assertEqual(experimental.definition.lifecycle, "experimental")
        stats = {"feed_id": experimental.definition.feed_id, "version": experimental.definition.version,
                 "synthetic": False, "simulated": False, "unique_profiles": 50, "visible_impressions": 250,
                 "selections": 100, "negative_reactions": 25, "intra_list_diversity": .55,
                 "position_control": "counterbalanced"}
        cases = ({"synthetic": True}, {"position_control": "none"}, {"unique_profiles": 4}, {"version": "2"},
                 {"simulated": True}, {"intra_list_diversity": .1}, {"selections": 10}, {"negative_reactions": 120})
        for invalid in cases:
            with self.subTest(invalid=invalid):
                summary = promotion_check(experimental, {**stats, **invalid})
                self.assertFalse(summary["eligible"])
                self.assertTrue(summary["failed_checks"])
                self.assertEqual(advance(experimental, approved=True, stats={**stats, **invalid}), experimental)
        promoted = advance(experimental, approved=True, stats=stats)
        self.assertEqual(promoted.definition.lifecycle, "global")
        self.assertEqual(promoted.definition.scope, "global")
        self.assertEqual(promoted.definition.feed_id, candidate.definition.feed_id)
        self.assertEqual(promoted.definition.filters, candidate.definition.filters)
        self.assertEqual(promoted.definition.weights, candidate.definition.weights)
        self.assertEqual(promoted.positive_profiles, 5)
        self.assertTrue(promotion_check(experimental, stats)["selection_95ci"])

    def test_synthetic_demo_only_allows_experimental(self):
        candidate, = self.proposals(synthetic_demo=True, aggregate_support={self.pair: 10})
        experimental = advance(candidate, approved=True)
        self.assertEqual(experimental.definition.lifecycle, "experimental")
        self.assertEqual(candidate.positive_profiles, 0)
        self.assertEqual(advance(experimental, approved=True), experimental)
        self.assertFalse(promotion_check(experimental)["eligible"])
        self.assertEqual(len(CarouselRanker(self.engine, [experimental.definition]).rank({}, {}, [])), 1)


class ExplorationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = read_json(ROOT / "data/fixtures/dev_catalog.json")
        cls.features = read_jsonl(ROOT / "data/fixtures/recommendation_demo/game_features.jsonl")
        cls.engine = RecommendationEngine(cls.catalog, cls.features)
        cls.profile = {"genres": ["race"], "likes": ["dev-005"]}
        cls.base = CarouselRanker(cls.engine)

    def test_opt_in_policies_keep_regular_feeds_and_enforce_local_relevance(self):
        default = ExplorationCarouselRanker(self.engine)
        self.assertEqual(default.rank(self.profile, {}, set()), self.base.rank(self.profile, {}, set()))
        vanilla = self.base.rank_feed("surprise", self.profile, {}, {"dev-021"}, limit_items=32)["items"]
        allowed = {item["game_id"]: item["score"] for item in vanilla}
        leaders = set()
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                ranker = ExplorationCarouselRanker(self.engine, exploration_definitions(strategy))
                row = ranker.rank_feed("surprise", self.profile, {}, {"dev-021"}, limit_items=32)
                self.assertTrue(row["version"].endswith(strategy))
                self.assertEqual({item["game_id"] for item in row["items"]}, allowed.keys())
                first = row["items"][0]
                leaders.add(first["game_id"])
                diagnostic = first["diagnostics"]["exploration"]
                self.assertAlmostEqual(diagnostic["relevance_score"], allowed[first["game_id"]])
                self.assertGreaterEqual(diagnostic["relevance_score"], diagnostic["relevance_floor"])
                self.assertAlmostEqual(diagnostic["relevance_floor"], .30 * vanilla[0]["score"])
                self.assertAlmostEqual(first["score"], sum(part["value"] for part in first["contributions"]))
                self.assertEqual(ranker.rank_feed("for-you", self.profile, {}, []),
                                 self.base.rank_feed("for-you", self.profile, {}, []))
        self.assertGreaterEqual(len(leaders), 2)

    def test_adaptive_phases(self):
        self.assertEqual(STAGE5_PARAMETERS.for_state(1, .2, .4)[0], "diversity")
        self.assertEqual(STAGE5_PARAMETERS.for_state(4, .2, .4)[0], "uncertainty")
        self.assertEqual(STAGE5_PARAMETERS.for_state(4, .8, .1)[0], "relevance")

    def test_benchmark_flattens_uniquely_and_reports_censoring(self):
        ids = self.engine.game_ids[:15]
        rows = [{"feed_id": name, "items": [{"game_id": game} for game in games]} for name, games in (
            ("first", ids[:3]), ("second", ids[2:6]),
        )]
        ranking, sources, fallback = flatten(rows, ids)
        self.assertEqual(ranking, ids[:BUDGET])
        self.assertEqual(sources[:6], ["first"] * 3 + ["second"] * 3)
        self.assertEqual(fallback, BUDGET - 6)
        measures = CatalogMeasures(self.engine, self.catalog, self.features)
        hit = metrics(measures, ranking, ids, {ids[7]}, ["race"], fallback)
        censored = metrics(measures, ranking, ids, {ids[10]}, ["race"], fallback)
        self.assertEqual(hit["first_relevant_impression"], 8)
        self.assertEqual(hit["success_at_5"], 0)
        self.assertEqual(hit["success_at_10"], 1)
        self.assertIsNone(censored["first_relevant_impression"])
        self.assertEqual(censored["restricted_first_relevant"], BUDGET)
        self.assertTrue(censored["censored"])
