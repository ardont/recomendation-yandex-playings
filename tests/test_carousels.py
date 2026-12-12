import unittest
from collections import Counter

from src.recommender.carousels import CarouselRanker, FeedDefinition, load_definitions
from src.recommender.engine import RecommendationEngine


def game(game_id, tags=(), genres=("puzzles",), title=None, description=""):
    return {"game_id": game_id, "genres": list(genres), "source_tags": list(tags),
            "title": title or game_id, "description": description}


class CarouselTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [
            game("logic", ["логика", "тайминг"]),
            game("reflex", ["сортировка", "реакция"], ["arcade"]),
            game("collection", ["коллекционирование"], ["casual"]),
            game("anchor", ["реакция", "тайминг"], ["race"]),
            game("calm", ["спокойная игра"], ["casual"]),
            game("unknown", [], []),
        ]
        self.engine = RecommendationEngine(self.catalog)
        self.ranker = CarouselRanker(self.engine)

    def test_independent_rankings_reverse_the_same_pair_without_optional_features(self):
        logic = self.ranker.rank_feed("think", {}, {}, {"anchor"}, limit_items=10)
        reaction = self.ranker.rank_feed("reaction", {}, {}, {"anchor"}, limit_items=10)
        self.assertEqual([r["game_id"] for r in logic["items"]], ["logic", "reflex"])
        self.assertEqual([r["game_id"] for r in reaction["items"]], ["reflex", "logic"])
        for row in (logic, reaction):
            for item in row["items"]:
                self.assertAlmostEqual(item["score"], sum(part["value"] for part in item["contributions"]))
                self.assertTrue(item["contributions"][0]["feature"]["id"])

    def test_determinism_duplicates_limits_and_skip(self):
        options = {"limit_rows": 6, "limit_items": 3}
        first = self.ranker.rank({}, {}, {"anchor"}, **options)
        self.assertEqual(first, self.ranker.rank({"skips": ["anchor"]}, {}, {"anchor"}, **options))
        self.assertGreaterEqual(len(first), 4)
        repeats = Counter(item["game_id"] for row in first for item in row["items"])
        self.assertLessEqual(max(repeats.values()), 2)
        self.assertNotIn("anchor", repeats)
        self.assertEqual(self.ranker.rank({}, {}, self.engine.game_ids), [])
        self.assertEqual(self.ranker.rank({}, {}, [], limit_items=0), [])
        for row in first:
            parts = row["diagnostics"]["contributions"]
            self.assertAlmostEqual(row["score"], sum(part["value"] for part in parts))

    def test_scoped_reactions_different_goals_and_unknown_time(self):
        long_profile = {"genres": ["puzzles"], "likes": ["logic"]}
        excluded = {"anchor", "collection"}
        session = {"likes": ["anchor"]}
        base = self.ranker.rank_feed("for-you", long_profile, {}, excluded)
        contextual = self.ranker.rank_feed("for-you", long_profile, session, excluded, {"goal": "react"})
        self.assertEqual(base["items"], contextual["items"])
        context = {"goal": "reaction"}
        prior = self.ranker.rank_feed("today", long_profile, {}, {"anchor"}, context)
        updated = self.ranker.rank_feed("today", long_profile, session, {"anchor"}, context)
        self.assertNotEqual(prior["score"], updated["score"])
        self.assertTrue(any("Реакции" in reason for reason in updated["reasons"]))
        self.assertIsNone(self.ranker.rank_feed("today", {}, {}, [], {"time_minutes": 5}))
        self.assertIsNone(self.ranker.rank_feed("today", {}, {}, [], {"goal": "unrecognized"}))
        self.assertEqual(self.ranker.rank_feed("relax", {}, {}, [])["items"][0]["game_id"], "calm")

    def test_updated_evidence_and_known_time(self):
        row = game("new", [], ["casual"])
        start = CarouselRanker(RecommendationEngine([*self.catalog, row]))
        self.assertNotIn("new", [i["game_id"] for i in start.rank_feed("think", {}, {}, [])["items"]])
        evidence = {"new": {
            "feature_version": "test-v2", "synthetic": True,
            "aspects": [{"tag_id": "skills.logic", "score": .92, "sentiment": "negative"}],
            "session_properties": {"startup_minutes": 1, "round_minutes": 3, "source_kind": "manual"},
        }}
        update = CarouselRanker(start.engine, start.definitions, evidence)
        items = update.rank_feed("today", {}, {}, [], {"goal": "think", "time_minutes": 4})["items"]
        self.assertEqual([row["game_id"] for row in items], ["new"])
        self.assertEqual(items[0]["diagnostics"]["feature_version"], "test-v2")
        self.assertEqual(items[0]["diagnostics"]["known_session_minutes"], 4)
        self.assertIsNone(update.rank_feed("today", {}, {}, [], {"goal": "think", "time_minutes": 3}))
        self.assertIsNone(update.rank_feed("think", {}, {}, [], version="missing"))
        with self.assertRaises(ValueError):
            CarouselRanker(start.engine, game_evidence=[{"game_id": "new"}, {"game_id": "new"}])

    def test_stats_are_versioned_and_synthetic_is_neutral(self):
        blank = self.ranker.rank_feed("think", {}, {}, [])
        stats = {"think:1": {"impressions": 70, "selections": 20, "synthetic": True}}
        self.assertEqual(blank, self.ranker.rank_feed("think", {}, {}, [], stats=stats))
        stats["think:1"]["synthetic"] = False
        improved = self.ranker.rank_feed("think", {}, {}, [], stats=stats)
        self.assertTrue(improved["diagnostics"]["real_stats_used"])
        self.assertGreater(improved["score"], blank["score"])
        self.assertEqual(improved["items"], blank["items"])
        self.assertEqual(blank, self.ranker.rank_feed("think", {}, {}, [], stats={"think:2": stats["think:1"]}))

    def test_candidate_is_hidden_and_definitions_are_unique(self):
        original = load_definitions()
        prototype = FeedDefinition("other", "1", "Демо", "personal", "discovery", {}, {"genres": 1}, "candidate")
        ranker = CarouselRanker(self.engine, [prototype, *original])
        self.assertIsNone(ranker.rank_feed("other", {}, {}, []))
        with self.assertRaises(ValueError):
            CarouselRanker(self.engine, [prototype, prototype])
