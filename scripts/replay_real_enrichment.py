"""Replay how an authorized card acquires new evidence without user history."""

import argparse
from hashlib import sha256
from pathlib import Path

from scripts.demo_game_enrichment import _feature_signatures
from src.enrichment.__main__ import TAXONOMY
from src.enrichment.evidence import ASPECT_METHODS
from src.enrichment.pipeline import _incoming, update_snapshot
from src.enrichment.sources import review_updates
from src.ingestion.export import _write_json
from src.ingestion.validation import MIN_REAL_GAMES
from src.recommender.io import iter_jsonl
from src.taxonomy.embeddings import MiniLMEncoder


def replay(package, game_id, out, encoder_factory, *, method="grounded", reviews=None):
    imported = _incoming(package)
    source = imported.report["source"]
    if source["kind"] != "authorized" or len(imported.catalog) < MIN_REAL_GAMES:
        raise ValueError(f"Use an authorized delivery of at least {MIN_REAL_GAMES} games")
    games = {row["game_id"]: row for row in imported.catalog}
    if game_id not in games:
        raise ValueError(f"Game {game_id!r} is absent from the delivery")
    game = games[game_id]
    if reviews:
        review_updates(reviews, {game_id: game}, {})
    description = {**game, "how_to_play": None, "source_tags": []}
    instruction = {**game, "source_tags": []}
    inputs = out / "inputs"
    inputs.mkdir(parents=True)
    _write_json(inputs / "source_tags.json", imported.source_tags)

    def apply_package(name, rows):
        _write_json(inputs / f"{name}.json", rows)
        path = inputs / f"{name}_package.json"
        _write_json(path, {"catalog": f"{name}.json", "source_tags": "source_tags.json", "source": source})
        return update_snapshot(
            out / "store", taxonomy_path=TAXONOMY, encoder_factory=encoder_factory,
            package=path, aspect_method=method,
        )

    existing = [row for key, row in games.items() if key != game_id]
    separate_add = len(existing) >= MIN_REAL_GAMES
    before = apply_package(
        "initial",
        existing if separate_add else [description if row["game_id"] == game_id else row for row in games.values()],
    )
    initial = apply_package("description", [description]) if separate_add else before
    stages = [
        ("description", initial), ("instruction", apply_package("instruction", [instruction])),
        ("source_tags", apply_package("source_tags_added", [game])),
    ]
    if reviews:
        result = update_snapshot(
            out / "store", taxonomy_path=TAXONOMY, encoder_factory=encoder_factory,
            reviews_path=reviews, aspect_method=method,
        )
        stages.append(("reviews", result))

    baseline = _feature_signatures(before.snapshot)
    trace = []
    for step, result in stages:
        path = result.snapshot
        current = _feature_signatures(path)
        unchanged = sum(current.get(key) == value for key, value in baseline.items() if key != game_id)
        if unchanged != len(games) - 1:
            raise ValueError(f"{step}: unrelated game features changed")
        evidence = next(row for row in iter_jsonl(path / "game_evidence.jsonl") if row["game_id"] == game_id)
        feature = next(row for row in iter_jsonl(path / "game_features.jsonl") if row["game_id"] == game_id)
        trace.append({
            "step": step, "snapshot_id": path.name, "feature_version": evidence["feature_version"],
            "aspects": {row["tag_id"]: row["score"] for row in evidence["aspects"]},
            "feature_row_sha256": current[game_id], "unrelated_feature_rows_identical": unchanged,
            "changed_games": len(result.changed_game_ids),
            "semantic_embedding_dimensions": len(feature.get("semantic_embedding") or ()),
        })
    report = {
        "synthetic": False, "game_id": game_id, "games": len(games),
        "separate_initial_upsert": separate_add, "aspect_method": method, "stages": trace,
        "delivery_manifest_sha256": sha256(package.read_bytes()).hexdigest(),
    }
    _write_json(out / "catalog_replay.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--reviews", type=Path, help="Optional authorized reviews for the selected game only")
    parser.add_argument("--aspect-method", choices=ASPECT_METHODS, default="grounded")
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    args = parser.parse_args()
    report = replay(
        args.package, args.game_id, args.out, lambda: MiniLMEncoder(args.cache, offline=True),
        method=args.aspect_method, reviews=args.reviews,
    )
    print(f"{report['games']} authorized games · {args.out / 'catalog_replay.json'}")


if __name__ == "__main__":
    main()
