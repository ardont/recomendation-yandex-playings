"""Verify the public ML carousel contract with the bundled CPU demo."""

import json
import sys
from pathlib import Path
from statistics import median
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.recommender.carousels import CarouselRanker
from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json, read_jsonl


def main():
    catalog = read_json(ROOT / "data/fixtures/dev_catalog.json")
    features = read_jsonl(ROOT / "data/fixtures/recommendation_demo/game_features.jsonl")
    evidence = ROOT / "data/fixtures/carousel_demo/game_evidence.jsonl"
    engine = RecommendationEngine(catalog, features)
    ranker = CarouselRanker(engine, game_evidence=evidence)
    exclusions = {"dev-005"}
    profiles = [{}, {"genres": ["puzzles"]}, {"genres": ["race"]}]
    before = ranker.rank(profiles[-1], {}, exclusions, limit_rows=6)
    after = ranker.rank({**profiles[-1], "likes": ["dev-005"]}, {}, exclusions, limit_rows=6)
    assert before[0]["feed_id"] != after[0]["feed_id"]
    pair = {"dev-016", "dev-024"}
    pair_scores = {}
    for feed in ("reaction", "familiar-mechanics"):
        row = ranker.rank_feed(feed, profiles[-1], {}, exclusions, limit_items=len(catalog))
        pair_scores[feed] = {item["game_id"]: item["score"] for item in row["items"] if item["game_id"] in pair}
    reaction, familiar = pair_scores.values()
    assert reaction["dev-024"] > reaction["dev-016"]
    assert familiar["dev-016"] > familiar["dev-024"]
    item_orders, elapsed = [], []
    for profile in (profiles[-1], {**profiles[-1], "likes": ["dev-005"]}):
        rank = ranker.rank_feed("for-you", profile, {}, exclusions, limit_items=5)
        item_orders.append([row["game_id"] for row in rank["items"]])
    assert item_orders[0] != item_orders[1]
    for profile in profiles:
        rows = ranker.rank(profile, {}, exclusions, limit_rows=6, limit_items=5)
        assert len(rows) >= 4
        assert json.loads(json.dumps(rows, allow_nan=False)) == rows
        assert all(game["game_id"] not in exclusions for row in rows for game in row["items"])
        for _ in range(12):
            start = perf_counter_ns()
            ranker.rank(profile, {}, exclusions, limit_rows=6, limit_items=5)
            elapsed.append((perf_counter_ns() - start) / 1e6)
    print(json.dumps({
        "synthetic": True,
        "profiles": [profile.get("genres", []) for profile in profiles],
        "cpu_median_ms": round(median(elapsed), 3),
        "before": [row["feed_id"] for row in before],
        "after": [row["feed_id"] for row in after],
        "personal_items_before": item_orders[0],
        "personal_items_after": item_orders[1],
        "same_pair_in_two_carousels": pair_scores,
        "promoted_carousel": after[0]["diagnostics"]["contributions"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
