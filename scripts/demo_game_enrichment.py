"""Replay the synthetic Stage 6 cold-start example with pinned CPU inference."""

import argparse
from hashlib import sha256
from pathlib import Path

from src.enrichment.__main__ import TAXONOMY
from src.enrichment.pipeline import update_snapshot
from src.ingestion.export import _write_json
from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json, read_jsonl, read_source_tags, write_jsonl
from src.taxonomy.embeddings import MiniLMEncoder


FIXTURES = Path("data/fixtures/enrichment")
GAME_ID = "enrich-beacon-archive"
STAGES = (
    ("description", {"package": FIXTURES / "package.json"}),
    ("instruction", {"package": FIXTURES / "with_instruction_package.json"}),
    ("reviews", {"reviews_path": FIXTURES / "reviews.json"}),
    ("contradiction", {"reviews_path": FIXTURES / "review_conflict.json"}),
    ("duplicate", {"reviews_path": FIXTURES / "review_duplicate.json"}),
)


def _topic_position(engine, field, topic):
    results = engine.rank({}, (), mode=field, filters={field: topic}, limit=len(engine.game_ids))
    for position, row in enumerate(results, 1):
        if row["game_id"] == GAME_ID:
            return {"position": position, "candidates": len(results), **row}
    return {"position": None, "candidates": len(results)}


def _feature_signatures(snapshot):
    path = snapshot / "game_features.jsonl"
    return {
        row["game_id"]: sha256(line).hexdigest()
        for line, row in zip(path.read_bytes().splitlines(), read_jsonl(path), strict=True)
    }


def _handoff(snapshot, directory):
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("catalog.json", "catalog_ml.json"):
        _write_json(directory / name, [row for row in read_json(snapshot / name) if row["game_id"] == GAME_ID])
    for name in ("game_features.jsonl", "game_evidence.jsonl", "source_revisions.jsonl"):
        write_jsonl(directory / name, (row for row in read_jsonl(snapshot / name) if row["game_id"] == GAME_ID))


def replay(output, cache, handoff=None):
    if (output / "current").is_symlink() or (output / "current").exists():
        raise FileExistsError("Choose a fresh output directory to replay all demo stages")
    encoder = MiniLMEncoder(cache, offline=True)

    def apply(**kwargs):
        return update_snapshot(output, taxonomy_path=TAXONOMY, encoder_factory=lambda: encoder, **kwargs)

    baseline = apply(package=FIXTURES.parent / "dev_catalog_package.json").snapshot
    expected = _feature_signatures(baseline)
    trace = []
    for name, inputs in STAGES:
        result = apply(**inputs)
        snapshot = result.snapshot
        signatures = _feature_signatures(snapshot)
        if any(signatures.get(game_id) != sha for game_id, sha in expected.items()):
            raise RuntimeError(f"{name}: unrelated features changed")
        catalog = read_json(snapshot / "catalog.json")
        engine = RecommendationEngine(
            catalog, read_jsonl(snapshot / "game_features.jsonl"),
            source_tags=read_source_tags(snapshot / "source_tags.json"),
        )
        evidence = next(row for row in read_jsonl(snapshot / "game_evidence.jsonl") if row["game_id"] == GAME_ID)
        revisions = [row for row in read_jsonl(snapshot / "source_revisions.jsonl") if row["game_id"] == GAME_ID]
        latest = revisions[-1]
        trace.append({
            "stage": name, "snapshot_id": snapshot.name, "changed_game_ids": list(result.changed_game_ids),
            "reviews_accepted_total": len(latest["inputs"]["reviews"]),
            "duplicate_reviews": result.duplicate_reviews, "ignored_reviews": result.ignored_reviews,
            "unchanged_baseline_features": len(expected), "feature_sha256": signatures[GAME_ID],
            "game_version_count": len(revisions), "evidence": evidence,
            "review_sentiment": latest["review_sentiment"],
            "topics": {
                "sorting": _topic_position(engine, "mechanics", "sorting"),
                "logic": _topic_position(engine, "skills", "logic"),
            },
        })
    report = {"synthetic": True, "game_id": GAME_ID, "baseline_snapshot_id": baseline.name, "stages": trace}
    _write_json(output / "demo_trace.json", report)
    if handoff:
        _handoff(baseline.parent / trace[0]["snapshot_id"], handoff / "description")
        _handoff(snapshot, handoff / "final")
        _write_json(handoff.parent / "demo_trace.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    parser.add_argument("--handoff-dir", type=Path, help="Optional directory for one-game samples")
    args = parser.parse_args()
    report = replay(args.output_dir, args.cache, args.handoff_dir)
    for item in report["stages"]:
        evidence = item["evidence"]
        tags = ", ".join(f"{row['tag_id']}={row['score']:.3f}" for row in evidence["aspects"])
        print(f"{item['stage']}: v{item['game_version_count']} | {tags or 'unknown'}")
    print(args.output_dir / "demo_trace.json")


if __name__ == "__main__":
    main()
