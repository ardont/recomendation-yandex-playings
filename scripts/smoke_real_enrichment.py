"""Verify an authorized replay with the Stage 6 carousel API from its checkout."""

import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.api.carousel_ranking import Context
from src.api.main import create_app
from src.ingestion.export import _write_json
from src.recommender.io import read_json


def smoke(replay, context, *, profile_genres=((), ("puzzles",), ("race",))):
    replay = replay.resolve()
    trace = read_json(replay / "catalog_replay.json")
    if trace["synthetic"]:
        raise ValueError("An authorized real-catalog replay is required")
    game_id = trace["game_id"]
    intent = Context.model_validate(context)
    stages = []
    with TemporaryDirectory(prefix="real-enrichment-api-") as directory, patch.dict(os.environ):
        for key in ("RECO_CATALOG_PATH", "RECO_FEATURES_PATH", "RECO_TAXONOMY_PATH",
                    "RECO_SOURCE_TAGS_PATH", "RECO_EVIDENCE_PATH"):
            os.environ.pop(key, None)
        for stage in trace["stages"]:
            snapshot = replay / "store" / "snapshots" / stage["snapshot_id"]
            os.environ["RECO_SNAPSHOT_PATH"] = str(snapshot)
            db = Path(directory) / f"{stage['step']}.sqlite3"
            with TestClient(create_app(database_path=db)) as client:
                catalog = client.get("/api/catalog").raise_for_status().json()
                engine = client.app.state.product.modes.engine
                assert not catalog["synthetic"] and len(engine.game_ids) == trace["games"]
                shelves = client.app.state.shelves
                assert shelves.evidence[game_id]["feature_version"] == stage["feature_version"]
                today = next(definition for definition in shelves.ranker.ranker.definitions
                             if definition.feed_id == "today")
                profiles = []
                for genres in profile_genres:
                    profile = client.post("/api/profiles").raise_for_status().json()["profile_id"]
                    route = f"/api/profiles/{profile}"
                    if genres:
                        client.put(route + "/genres", json={"genres": list(genres)}).raise_for_status()
                    session = client.post(route + "/carousel-session", json={"context": context}).raise_for_status().json()
                    layout = client.get(route + "/carousels", params={
                        "session_id": session["session_id"],
                    }).raise_for_status().json()
                    assert not layout["synthetic"]
                    feeds = layout["carousels"]
                    assert feeds and all(feed["items"] for feed in feeds)
                    positions = [
                        {"feed_id": row["feed_id"], "position": index, "score": item["score"], "reasons": item["reasons"]}
                        for row in feeds for index, item in enumerate(row["items"], 1)
                        if item["game_id"] == game_id
                    ]
                    full = shelves.ranker.rank_feed(
                        today.feed_id, today.version, {"genres": list(genres)}, {}, (), intent,
                        limit_items=trace["games"],
                    )
                    candidates = full["items"] if full else []
                    candidate_position = next(
                        (index for index, item in enumerate(candidates, 1) if item["game_id"] == game_id), None,
                    )
                    profiles.append({
                        "genres": list(genres), "visible_feeds": len(feeds), "target": positions,
                        "today_candidate_position": candidate_position, "today_candidates": len(candidates),
                    })
                stages.append({
                    "step": stage["step"], "resolved_tag_games": int(engine.blocks["source_tags"].known.sum()),
                    "algorithm_version": shelves.algorithm_version, "profiles": profiles,
                })
    return {"game_id": game_id, "games": trace["games"], "context": context, "stages": stages}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--mood")
    parser.add_argument("--theme")
    parser.add_argument("--goal")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    context = {key: value for key in ("mood", "theme", "goal") if (value := getattr(args, key))}
    report = smoke(args.replay, context)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(args.output, report)
    print(args.output)


if __name__ == "__main__":
    main()
