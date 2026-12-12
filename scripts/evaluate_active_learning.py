"""Evaluate fixed and actively acquired reactions against a locked ranking holdout."""

import argparse
import csv
import json
import platform
import statistics
import sys
from dataclasses import asdict
from pathlib import Path
from time import perf_counter_ns

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.evaluate import MODELS, digest, validate_protocol
from src.recommender.engine import RecommendationEngine
from src.recommender.exploration import STRATEGIES, Explorer
from src.recommender.io import read_json, read_jsonl, read_source_tags
from src.recommender.metrics import K, CatalogMeasures


MEASURES = (
    "precision_at_5", "ndcg_at_5", "recall_at_5", "mrr", "intra_list_diversity",
    "diversity_observed_pairs", "relevant_cross_genre", "known_characteristics", "new_characteristics",
    "known_characteristics_share", "new_characteristics_share",
)


def verify_baseline(config):
    for name, expected in config["frozen_sha256"].items():
        if digest(ROOT / name) != expected:
            raise ValueError(f"Изменился зафиксированный файл этапа 3: {name}")


def fallback_protocol(catalog, stage3, settings):
    validate_protocol(catalog, stage3)
    profiles = []
    for row in stage3["profiles"]:
        supplement = settings["fallback_relevance"][row["id"]]
        likes = set(supplement["query_likes"])
        for reaction in row["feedback"]:
            if (reaction["game_id"] in likes) != (reaction["reaction"] == "like"):
                raise ValueError(f"Oracle изменил исходную реакцию {row['id']}: {reaction}")
        if set(row["relevant"]["development"]) != likes.intersection(stage3["splits"]["development"]):
            raise ValueError(f"Oracle изменил разметку development для {row['id']}")
        profiles.append({
            **{key: row[key] for key in ("id", "genres", "reference_genres")},
            "query_likes": supplement["query_likes"],
            "fixed_feedback": [reaction["game_id"] for reaction in row["feedback"]]
            + supplement["additional_fixed_feedback"],
            "holdout_relevance": dict.fromkeys(row["relevant"]["holdout"], 1),
        })
    return {
        "name": "stage3_locked_holdout",
        "query": stage3["splits"]["feedback"] + stage3["splits"]["development"],
        "holdout": stage3["splits"]["holdout"],
        "profiles": profiles,
    }


def extended_protocol(catalog, benchmark, budget):
    """Adapt Data Engineering's validated protocol without inferring unknown feedback."""
    candidates = validate_protocol(catalog, benchmark)
    development = candidates["development"]
    profiles = []
    for row in benchmark["profiles"]:
        feedback = [reaction["game_id"] for reaction in row["feedback"]]
        profiles.append({
            **{key: row[key] for key in ("id", "genres", "reference_genres")},
            "query": feedback + development,
            "query_likes": [reaction["game_id"] for reaction in row["feedback"] if reaction["reaction"] == "like"]
            + [game_id for game_id in development if game_id in row["relevant"]["development"]],
            "fixed_feedback": feedback + development[:max(0, budget - len(feedback))],
            "holdout_relevance": dict.fromkeys(row["relevant"]["holdout"], 1),
        })
    return {
        "name": benchmark["benchmark_id"],
        "annotation_status": benchmark.get("annotation_status"),
        "query": benchmark["splits"]["feedback"] + development,
        "holdout": candidates["holdout"],
        "profiles": profiles,
    }


def validate_benchmark(catalog, protocol, budget):
    all_ids = {row["game_id"] for row in catalog}
    if len(all_ids) != len(catalog):
        raise ValueError("Повтор игры в каталоге")
    query, holdout = set(protocol["query"]), set(protocol["holdout"])
    if (len(query) < budget or len(holdout) < K or query & holdout or not (query | holdout) <= all_ids
        or len(query) != len(protocol["query"]) or len(holdout) != len(protocol["holdout"])):
        raise ValueError("Query и holdout должны состоять из непересекающихся ID входного каталога")
    profiles = protocol["profiles"]
    if len(profiles) < 3 or len({row["id"] for row in profiles}) != len(profiles):
        raise ValueError("Нужны три или более различных профиля")
    for row in profiles:
        liked, fixed, grades = set(row["query_likes"]), row["fixed_feedback"], row["holdout_relevance"]
        effective = row.get("query", protocol["query"])
        allowed = set(effective)
        if len(allowed) < budget or len(allowed) != len(effective) or not allowed <= query:
            raise ValueError(f"{row['id']}: индивидуальный пул должен входить в query")
        if (len(fixed) < budget or len(set(fixed)) != len(fixed) or not set(fixed) <= allowed
            or not liked <= allowed or fixed[0] not in liked):
            raise ValueError(f"{row['id']}: обязательны начальный лайк и фиксированная последовательность в query")
        if not row["reference_genres"]:
            raise ValueError(f"{row['id']}: нужны опорные жанры")
        if (not set(grades) <= holdout or any(type(value) is not int or not 0 <= value <= 3
                                            for value in grades.values()) or not any(grades.values())):
            raise ValueError(f"{row['id']}: оценки holdout должны лежать в диапазоне 0–3")
    return [row["game_id"] for row in catalog if row["game_id"] in holdout]


def user_state(persona, seen):
    likes = set(persona["query_likes"])
    return {
        "genres": persona["genres"],
        "likes": [game_id for game_id in seen if game_id in likes],
        "dislikes": [game_id for game_id in seen if game_id not in likes],
    }


def evaluate_state(engine, measures, persona, state, seen, holdout, repeats):
    excluded = set(engine.game_ids) - set(holdout)
    ranked = [row["game_id"] for row in engine.rank(state, excluded, limit=len(holdout))]
    if len(ranked) != len(holdout) or set(ranked) != set(holdout):
        raise RuntimeError("Ранжирование вышло за границы holdout")
    samples = []
    for _ in range(repeats):
        t0 = perf_counter_ns()
        engine.rank(state, excluded, limit=K)
        samples.append((perf_counter_ns() - t0) / 1_000_000)
    return {
        **measures.metrics(ranked, holdout, persona["holdout_relevance"], persona["reference_genres"], seen),
        "ranking_latency_ms": statistics.median(samples),
        "likes_received": len(state["likes"]),
    }


def active_run(engine, measures, persona, pool, holdout, settings, strategy, seed):
    explorer = Explorer(
        engine, measures, seed=seed, floor_ratio=settings["relevance_floor_ratio"],
        hybrid_relevance=settings["hybrid_relevance_weight"],
    )
    seen = [persona["fixed_feedback"][0]]
    run = []
    budget = max(settings["checkpoints"])
    for interaction in range(1, budget + 1):
        state = user_state(persona, seen)
        latency, selection = None, None
        if interaction > 1:
            t0 = perf_counter_ns()
            selection = explorer.choose(state, pool, seen, strategy)
            latency = (perf_counter_ns() - t0) / 1_000_000
            if selection is None:
                break
            seen.append(selection.game_id)
            state = user_state(persona, seen)
        current = seen[-1]
        run.append({
            "policy": strategy, "profile": persona["id"], "seed": seed, "interactions": interaction,
            "query_game": current, "reaction": "like" if current in state["likes"] else "dislike",
            "query_latency_ms": latency,
            "selection": asdict(selection) if selection else None,
            **evaluate_state(engine, measures, persona, state, seen, holdout, 1),
        })
    return run


def average_rows(rows):
    result = {}
    for name in MEASURES:
        observed = [row[name] for row in rows if row[name] is not None]
        result[name] = statistics.mean(observed) if observed else None
    for name in ("ranking_latency_ms", "query_latency_ms"):
        observed = [row[name] for row in rows if row.get(name) is not None]
        result[name] = statistics.median(observed) if observed else None
        result[name.replace("_ms", "_p95_ms")] = float(np.percentile(observed, 95)) if observed else None
    result["likes_received"] = statistics.mean(row["likes_received"] for row in rows)
    result["samples"] = len(rows)
    return result


def summaries(rows, key, names, checkpoints):
    summary = []
    for name in names:
        for count in checkpoints:
            group = [row for row in rows if row[key] == name and row["interactions"] == count]
            if group:
                summary.append({key: name, "interactions": count, **average_rows(group)})
    return summary


def learning_speed(runs, settings):
    target = settings["target_precision_at_5"]
    budget = max(settings["checkpoints"])
    result = []
    for strategy in STRATEGIES:
        policy_runs = [run for run in runs if run[0]["policy"] == strategy]
        complete = [run for run in policy_runs if len(run) == budget]
        hits = [hit for run in policy_runs
                if (hit := next((row["interactions"] for row in run if row["precision_at_5"] >= target), None))]
        latency = [row["query_latency_ms"] for run in policy_runs for row in run[1:]]
        ndcg_curve = [statistics.mean(row["ndcg_at_5"] for row in run) for run in complete]
        result.append({
            "policy": strategy,
            "runs": len(policy_runs),
            "complete": len(complete),
            "target_reached": len(hits),
            "median_interactions_to_target": statistics.median(hits) if hits else None,
            "mean_ndcg_first_10": statistics.mean(ndcg_curve) if ndcg_curve else None,
            "positive_queries_after_anchor_share": (
                sum(row["reaction"] == "like" for run in policy_runs for row in run[1:]) / len(latency)
                if latency else None
            ),
            "query_latency_ms": statistics.median(latency) if latency else None,
            "query_latency_p95_ms": float(np.percentile(latency, 95)) if latency else None,
        })
    return result


def evaluate(catalog, features, tags, protocol, settings, weights, repeats):
    checkpoints = settings["checkpoints"]
    holdout = validate_benchmark(catalog, protocol, max(checkpoints))
    engines = {name: RecommendationEngine(catalog, features, source_tags=tags, model=name, config=weights)
               for name in MODELS}
    engine = engines[settings["base_model"]]
    if not engine.blocks["semantic"].known.any() or not engine.blocks["source_tags"].known.any():
        raise ValueError("Для оценки M0–M6 нужны подготовленные эмбеддинги и исходные теги")
    measures = CatalogMeasures(engine, catalog, features)
    fixed = []
    for name, model in engines.items():
        for profile in protocol["profiles"]:
            for count in checkpoints:
                seen = profile["fixed_feedback"][:count]
                fixed.append({
                    "model": name, "profile": profile["id"], "interactions": count,
                    **evaluate_state(model, measures, profile, user_state(profile, seen), seen, holdout, repeats),
                })
    runs = [
        active_run(engine, measures, persona, persona.get("query", protocol["query"]),
                   holdout, settings, name, seed)
        for persona in protocol["profiles"] for seed in settings["seeds"] for name in STRATEGIES
    ]
    steps = [row for run in runs for row in run]
    return {
        "synthetic": all(row.get("synthetic") is True for row in catalog),
        "benchmark": protocol["name"],
        "holdout": holdout,
        "protocol": protocol,
        "checkpoints": checkpoints,
        "seeds": settings["seeds"],
        "base_model": settings["base_model"],
        "stage3_commit": settings["stage3_commit"],
        "relevance_floor_ratio": settings["relevance_floor_ratio"],
        "hybrid_relevance_weight": settings["hybrid_relevance_weight"],
        "target_precision_at_5": settings["target_precision_at_5"],
        "fixed_results": fixed,
        "fixed_summary": summaries(fixed, "model", MODELS, checkpoints),
        "active_steps": steps,
        "active_summary": summaries(steps, "policy", STRATEGIES, range(1, max(checkpoints) + 1)),
        "learning_speed": learning_speed(runs, settings),
    }


def write_results(path, data):
    path.mkdir(parents=True, exist_ok=True)
    (path / "exploration_results.json").write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, indent=1) + "\n", encoding="utf-8"
    )
    fields = [
        "experiment", "name", "profile", "seed", "interactions", *MEASURES,
        "ranking_latency_ms", "ranking_latency_p95_ms", "query_latency_ms", "query_latency_p95_ms",
        "likes_received", "samples", "top_5", "relevant_ids", "cross_genre_ids", "query_game", "reaction",
    ]
    with (path / "exploration_results.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for experiment in ("fixed_results", "fixed_summary", "active_steps", "active_summary"):
            for row in data[experiment]:
                encoded = {key: "|".join(value) if isinstance(value, list) else value
                           for key, value in row.items()}
                writer.writerow({"experiment": experiment, "name": row.get("model", row.get("policy")), **encoded})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--features", required=True, type=Path)
    parser.add_argument("--source-tags", type=Path)
    parser.add_argument("--benchmark", type=Path, help="расширенный benchmark с независимыми query и holdout")
    parser.add_argument("--settings", type=Path, default=ROOT / "data/fixtures/active_learning_protocol.json")
    parser.add_argument("--output", type=Path, default=ROOT / "data/experiments/stage4")
    parser.add_argument("--latency-repeats", type=int, default=20)
    args = parser.parse_args()
    if args.latency_repeats < 1:
        parser.error("--latency-repeats должен быть положительным")
    settings = read_json(args.settings)
    verify_baseline(settings)
    catalog = read_json(args.catalog)
    if args.benchmark:
        protocol = read_json(args.benchmark)
        if protocol.get("catalog_sha256") and digest(args.catalog) != protocol["catalog_sha256"]:
            parser.error("SHA-256 каталога отличается от снимка benchmark")
        if protocol.get("synthetic") is True and any(game.get("synthetic") is not True for game in catalog):
            parser.error("Протокол benchmark требует синтетический каталог")
        if "splits" in protocol:
            protocol = extended_protocol(catalog, protocol, max(settings["checkpoints"]))
    else:
        stage3 = read_json(ROOT / "data/fixtures/recommendation_profiles.json")
        if digest(args.catalog) != stage3["catalog_sha256"]:
            parser.error("Для зафиксированного holdout нужен исходный снимок каталога этапа 3")
        protocol = fallback_protocol(catalog, stage3, settings)
    tags = read_source_tags(args.source_tags) if args.source_tags else None
    weights = read_json(ROOT / "src/recommender/models.json")
    results = evaluate(catalog, read_jsonl(args.features), tags, protocol, settings, weights, args.latency_repeats)
    results["provenance"] = {
        "sha256": {key: digest(getattr(args, key)) for key in ("catalog", "features", "source_tags", "settings", "benchmark")
                   if getattr(args, key)},
        "python": platform.python_version(), "machine": platform.machine(),
        "fixed_latency_repeats": args.latency_repeats, "latency_clock": "perf_counter_ns",
    }
    write_results(args.output, results)
    for row in results["learning_speed"]:
        print(row["policy"], row["complete"], "/", row["runs"], "NDCG(1–10)", row["mean_ndcg_first_10"])
    print(args.output.resolve())


if __name__ == "__main__":
    main()
