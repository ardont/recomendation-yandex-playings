"""Measure an offline synthetic import, one changed item and a duplicate retry."""

import argparse
import platform
import resource
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from src.enrichment.__main__ import TAXONOMY
from src.enrichment.pipeline import update_snapshot
from src.ingestion.export import _write_json
from src.recommender.io import iter_jsonl, read_json
from src.taxonomy.embeddings import MiniLMEncoder


FIXTURES = Path("data/fixtures/enrichment/ablation")


def _inputs(directory, size, reviews_per_game):
    examples = read_json(FIXTURES / "catalog.json")
    review_examples = read_json(FIXTURES / "reviews.json")
    manifest = read_json(FIXTURES / "package.json")
    games, reviews = [], []
    for index in range(size):
        exemplar = examples[index % len(examples)]
        game_id = f"load-{index + 1:05d}"
        games.append({
            **exemplar, "game_id": game_id, "title": f"{exemplar['title']} {index + 1}",
            "description": f"{exemplar['description']} Карточка испытания {index + 1}.",
            "launch_url": f"https://stage7-fixture.invalid/play/{game_id}",
            "source_url": f"https://stage7-fixture.invalid/catalog/{game_id}",
        })
        for repeat in range(reviews_per_game):
            example = review_examples[(index + repeat) % len(review_examples)]
            reviews.append({
                **example, "game_id": game_id, "source_ref": f"https://stage7-fixture.invalid/{game_id}/{repeat}",
                "text": f"{example['text']} Заметка {repeat + 1} для карточки {index + 1}.",
            })
    directory.mkdir()
    _write_json(directory / "catalog.json", games)
    _write_json(directory / "source_tags.json", read_json(FIXTURES / "source_tags.json"))
    _write_json(directory / "package.json", manifest)
    _write_json(directory / "reviews.json", reviews)
    updated = games[size // 2]["game_id"]
    _write_json(directory / "delta.json", [{
        "game_id": updated, "synthetic": True,
        "source_ref": f"https://stage7-fixture.invalid/{updated}/new",
        "timestamp": "2026-12-13T00:15:00Z",
        "text": "Удобно выбирать дорогу по карте через несколько развилок к точке назначения.",
    }])
    return updated


def _signatures(path):
    with path.open("rb") as source:
        return {
            row["game_id"]: sha256(line).hexdigest()
            for row, line in zip(iter_jsonl(path), source, strict=True)
        }


def measure(output, size, reviews_per_game):
    output.mkdir(parents=True, exist_ok=True)
    inputs = output / "inputs"
    updated = _inputs(inputs, size, reviews_per_game)
    encoder_starts = 0

    def encoder_factory():
        nonlocal encoder_starts
        encoder_starts += 1
        return MiniLMEncoder(output / "embeddings.sqlite", offline=True)

    def apply(**kwargs):
        start = perf_counter()
        result = update_snapshot(
            output / "store", taxonomy_path=TAXONOMY, encoder_factory=encoder_factory,
            aspect_method="grounded", **kwargs,
        )
        return result, perf_counter() - start

    first, first_seconds = apply(package=inputs / "package.json", reviews_path=inputs / "reviews.json")
    delta, delta_seconds = apply(reviews_path=inputs / "delta.json")
    retry, retry_seconds = apply(reviews_path=inputs / "delta.json")
    baseline = _signatures(first.snapshot / "game_features.jsonl")
    changed = _signatures(delta.snapshot / "game_features.jsonl")
    unchanged = sum(changed.get(key) == value for key, value in baseline.items() if key != updated)
    if (
        len(baseline) != size or len(changed) != size or len(first.changed_game_ids) != size
        or delta.changed_game_ids != (updated,) or unchanged != size - 1
        or retry.changed_game_ids or retry.snapshot != delta.snapshot or retry.duplicate_reviews != 1
        or encoder_starts != 2
    ):
        raise RuntimeError("The synthetic import, selective update or duplicate replay failed")

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    report = {
        "synthetic": True, "games": size, "review_records_per_game": reviews_per_game,
        "platform": f"{platform.system()}/{platform.machine()}", "python": platform.python_version(),
        "initial_seconds": round(first_seconds, 3), "single_update_seconds": round(delta_seconds, 3),
        "duplicate_retry_seconds": round(retry_seconds, 3),
        "peak_rss_mib": round(rss / (2**20 if platform.system() == "Darwin" else 2**10), 1),
        "initial_snapshot": first.snapshot.name, "updated_snapshot": delta.snapshot.name,
        "changed_game_ids": delta.changed_game_ids, "unrelated_feature_rows_identical": unchanged,
        "retry_same_snapshot": retry.snapshot == delta.snapshot, "encoder_starts": encoder_starts,
    }
    _write_json(output / "scale_report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="Fresh working directory for synthetic inputs and snapshots")
    parser.add_argument("--games", type=int, default=1000)
    parser.add_argument("--reviews-per-game", type=int, default=3)
    args = parser.parse_args()
    if args.games < 2 or args.reviews_per_game < 0:
        parser.error("Use at least two games and a nonnegative review count")
    report = measure(args.out, args.games, args.reviews_per_game)
    print(f"{report['games']} synthetic games · {args.out / 'scale_report.json'}")


if __name__ == "__main__":
    main()
