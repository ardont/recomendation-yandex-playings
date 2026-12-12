"""Compare M0–M6 on fixed feedback and identical candidate pools."""

import argparse
import csv
import hashlib
import json
import platform
import statistics
import sys
from pathlib import Path
from time import perf_counter_ns

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json, read_jsonl, read_source_tags


MODELS = tuple(f"M{number}" for number in range(7))
PREFIXES = (0, 1, 3, 5)
SPLITS = ("development", "holdout")
K = 5


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_protocol(catalog, protocol):
    catalog_ids = {game["game_id"] for game in catalog}
    genres = {genre for game in catalog for genre in game.get("genres", ())}
    assigned = set()
    pools = {}
    for name in ("feedback", *SPLITS):
        ids = protocol["splits"][name]
        ids_set = set(ids)
        if len(ids_set) < K or len(ids) != len(ids_set) or assigned & ids_set:
            raise ValueError(f"{name}: нужно {K}+ уникальных игр и непересекающиеся выборки")
        assigned |= ids_set
        pools[name] = ids_set
    if assigned != catalog_ids:
        raise ValueError("Разбиение должно покрывать ровно игры входного каталога")

    profiles = protocol["profiles"]
    if len(profiles) < 3 or len({row["id"] for row in profiles}) != len(profiles):
        raise ValueError("Нужны как минимум три разных профиля")
    for profile in profiles:
        feedback = profile["feedback"]
        ids = {row["game_id"] for row in feedback}
        if (len(feedback) < max(PREFIXES) or len(ids) != len(feedback) or not ids <= pools["feedback"]
            or any(row["reaction"] not in ("like", "dislike") for row in feedback)):
            raise ValueError(f"{profile['id']}: реакции должны быть на разные игры из feedback")
        if (not profile["reference_genres"]
            or not set(profile["reference_genres"] + profile["genres"]) <= genres):
            raise ValueError(f"{profile['id']}: используйте известные опорные и выбранные жанры")
        for split in SPLITS:
            labels = profile["relevant"][split]
            if not labels or not set(labels) <= pools[split] or any(not reason for reason in labels.values()):
                raise ValueError(f"{profile['id']}: релевантность {split} должна иметь обоснования")
    return {
        split: [game["game_id"] for game in catalog if game["game_id"] in pools[split]]
        for split in SPLITS
    }


def apply_feedback(profile, count):
    prefix = profile["feedback"][:count]
    return {
        "genres": profile["genres"],
        "likes": [row["game_id"] for row in prefix if row["reaction"] == "like"],
        "dislikes": [row["game_id"] for row in prefix if row["reaction"] == "dislike"],
    }


def measure(engine, profile, excluded, repeats):
    ranked = engine.rank(profile, excluded, K)  # Warm caches outside the measurement.
    samples = []
    for _ in range(repeats):
        start = perf_counter_ns()
        engine.rank(profile, excluded, K)
        samples.append((perf_counter_ns() - start) / 1_000_000)
    return [row["game_id"] for row in ranked], samples


def rank_change(engine, catalog, profile, candidates, before_count, after_count):
    excluded = catalog.keys() - set(candidates)
    ranks = []
    for count in (before_count, after_count):
        rows = engine.rank_details(apply_feedback(profile, count), excluded, len(candidates))
        ranks.append({row["game_id"]: {"rank": rank, **row} for rank, row in enumerate(rows, 1)})
    before, after = ranks
    changed = [
        game_id for game_id in profile["relevant"]["holdout"]
        if before[game_id]["rank"] != after[game_id]["rank"]
    ]
    if changed:
        game_id = max(changed, key=lambda key: abs(after[key]["rank"] - before[key]["rank"]))
        return {
            "profile": profile["id"],
            "game_id": game_id,
            "title": catalog[game_id]["title"],
            "model": engine.model,
            "before_reactions": before_count,
            "after_reactions": after_count,
            "before": before[game_id],
            "after": after[game_id],
        }
    return None


def evaluate(catalog, features, dictionary, protocol, config, repeats):
    candidates = validate_protocol(catalog, protocol)
    if set(config["models"]) != set(MODELS) or config["models"]["M0"]:
        raise ValueError("Конфигурация должна содержать M0–M6, M0 использует фиксированный порядок")
    by_id = {game["game_id"]: game for game in catalog}
    engines = {
        name: RecommendationEngine(catalog, features, source_tags=dictionary, model=name, config=config)
        for name in MODELS
    }
    coverage = {
        name: int(block.known.sum()) for name, block in engines["M6"].blocks.items()
        if name != "legacy_taxonomy"
    }
    if not all(coverage[name] for name in ("genres", "tfidf", "semantic", "source_tags")) or not any(
        count for name, count in coverage.items() if name not in ("genres", "tfidf", "semantic", "source_tags")
    ):
        raise ValueError("Для сравнения M0–M6 нужны жанры, TF-IDF, семантика, исходные теги и таксономия")
    rows, aggregates = [], []
    for split, pool in candidates.items():
        excluded = by_id.keys() - set(pool)
        for name, engine in engines.items():
            baseline_precision = {}
            for count in PREFIXES:
                block_rows, latency_samples = [], []
                for profile in protocol["profiles"]:
                    ids, times = measure(engine, apply_feedback(profile, count), excluded, repeats)
                    if len(ids) != K or not set(ids) <= set(pool) or len(set(ids)) != K:
                        raise RuntimeError(f"{name}: неверная выдача для {profile['id']} в {split}")
                    if name == "M0" and ids != pool[:K]:
                        raise RuntimeError("M0 изменил фиксированный порядок каталога")
                    relevant = [game_id for game_id in ids if game_id in profile["relevant"][split]]
                    reference = set(profile["reference_genres"])
                    cross_genre = [
                        game_id for game_id in relevant
                        if by_id[game_id]["genres"] and reference.isdisjoint(by_id[game_id]["genres"])
                    ]
                    precision = len(relevant) / K
                    origin = baseline_precision.setdefault(profile["id"], precision)
                    block_rows.append({
                        "split": split, "model": name, "profile": profile["id"], "reactions": count,
                        "precision_at_5": precision, "delta_vs_0": round(precision - origin, 6),
                        "relevant_cross_genre": len(cross_genre),
                        "latency_median_ms": round(statistics.median(times), 6),
                        "latency_p95_ms": round(float(np.percentile(times, 95)), 6),
                        "top_5": ids, "relevant_ids": relevant, "cross_genre_ids": cross_genre,
                    })
                    latency_samples.extend(times)
                rows.extend(block_rows)
                aggregates.append({
                    "split": split, "model": name, "profile": "macro", "reactions": count,
                    "precision_at_5": round(statistics.mean(row["precision_at_5"] for row in block_rows), 6),
                    "delta_vs_0": round(statistics.mean(row["delta_vs_0"] for row in block_rows), 6),
                    "relevant_cross_genre": sum(row["relevant_cross_genre"] for row in block_rows),
                    "latency_median_ms": round(statistics.median(latency_samples), 6),
                    "latency_p95_ms": round(float(np.percentile(latency_samples, 95)), 6),
                })

    changes = [
        change for profile in protocol["profiles"]
        for before, after in zip(PREFIXES, PREFIXES[1:])
        if (change := rank_change(engines["M6"], by_id, profile, candidates["holdout"], before, after))
    ]
    return {
        "synthetic": all(game.get("synthetic") is True for game in catalog),
        "game_count": len(catalog),
        "candidate_order": candidates,
        "feedback": {row["id"]: row["feedback"] for row in protocol["profiles"]},
        "coverage": coverage,
        "profile_results": rows,
        "aggregate_results": aggregates,
        "rank_changes": changes,
    }


def write_results(output, results):
    output.mkdir(parents=True, exist_ok=True)
    text = json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False)
    (output / "ranking_results.json").write_text(text + "\n", encoding="utf-8")
    with (output / "ranking_results.csv").open("w", encoding="utf-8", newline="") as file:
        fields = [*results["aggregate_results"][0], "top_5", "relevant_ids", "cross_genre_ids"]
        writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in results["profile_results"] + results["aggregate_results"]:
            writer.writerow({key: "|".join(value) if isinstance(value, list) else value
                             for key, value in row.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--features", required=True, type=Path)
    parser.add_argument("--source-tags", type=Path)
    parser.add_argument("--profiles", type=Path, default=ROOT / "data/fixtures/recommendation_profiles.json")
    parser.add_argument("--config", type=Path, default=ROOT / "src/recommender/models.json")
    parser.add_argument("--output", type=Path, default=ROOT / "data/experiments/stage3")
    parser.add_argument("--repeats", type=int, default=60)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats должен быть положительным")

    catalog, protocol, config = map(read_json, (args.catalog, args.profiles, args.config))
    if protocol.get("catalog_sha256") and digest(args.catalog) != protocol["catalog_sha256"]:
        parser.error("SHA-256 каталога не совпадает со снимком ручной разметки")
    if protocol.get("synthetic") is True and any(game.get("synthetic") is not True for game in catalog):
        parser.error("Протокол требует синтетический каталог")
    dictionary = read_source_tags(args.source_tags) if args.source_tags else None
    results = evaluate(catalog, read_jsonl(args.features), dictionary, protocol, config, args.repeats)
    results["provenance"] = {
        "catalog_sha256": digest(args.catalog),
        "features_sha256": digest(args.features),
        "profiles_sha256": digest(args.profiles),
        "config_sha256": digest(args.config),
        "source_tags_sha256": digest(args.source_tags) if args.source_tags else None,
        "python": platform.python_version(),
        "machine": platform.machine(),
        "system": platform.system(),
        "numpy": np.__version__,
        "latency": {"repetitions_per_case": args.repeats, "clock": "perf_counter_ns", "warmup_calls": 1},
    }
    write_results(args.output, results)
    for row in results["aggregate_results"]:
        if row["split"] == "holdout" and row["reactions"] == max(PREFIXES):
            print(f"{row['model']} P@5={row['precision_at_5']:.3f} "
                  f"cross-genre={row['relevant_cross_genre']} "
                  f"p50={row['latency_median_ms']:.3f}ms")
    print(args.output.resolve())


if __name__ == "__main__":
    main()
