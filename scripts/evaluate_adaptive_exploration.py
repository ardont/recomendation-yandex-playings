"""Tune on two development rotations, then run a separately locked comparison."""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.evaluate import digest, validate_protocol
from scripts.evaluate_active_learning import extended_protocol, user_state, validate_benchmark
from src.recommender.adaptive_exploration import AdaptiveParameters, ObjectiveExplorer
from src.recommender.engine import RecommendationEngine
from src.recommender.exploration import STRATEGIES, Explorer
from src.recommender.io import read_json, read_jsonl, read_source_tags
from src.recommender.metrics import K, CatalogMeasures


POLICIES = (*STRATEGIES, "static_mix", "adaptive")
OBJECTIVE_METRICS = (
    "ndcg_at_5", "precision_at_5", "relevant_cross_genre", "new_characteristics",
    "new_characteristics_share",
)
RUN_METRICS = ("mean_ndcg_at_5", *OBJECTIVE_METRICS,
               "positive_query_share", "positive_query_yield", "answered")


def development_protocols(catalog, protocol, settings):
    """Split only development IDs. Both rotations retain the original first like."""
    pools = validate_protocol(catalog, protocol)
    salt = settings["development_split_salt"]
    shuffled = sorted(pools["development"], key=lambda game_id: hashlib.sha256(
        f"{salt}:{game_id}".encode()
    ).digest())
    halves = (set(shuffled[::2]), set(shuffled[1::2]))
    rotations = []
    for number, held in enumerate(halves, 1):
        candidates = [game_id for game_id in pools["development"] if game_id in held]
        available = [game_id for game_id in pools["development"] if game_id not in held]
        personas = []
        for source in protocol["profiles"]:
            labeled = source["feedback"]
            positives = source["relevant"]["development"]
            if labeled[0]["reaction"] != "like" or not held.intersection(positives):
                raise ValueError(f"{source['id']}: нужен общий первый лайк и позитивы в development fold {number}")
            personas.append({
                **{key: source[key] for key in ("id", "genres", "reference_genres")},
                "query": [row["game_id"] for row in labeled] + available,
                "query_likes": [row["game_id"] for row in labeled if row["reaction"] == "like"]
                + [game_id for game_id in available if game_id in positives],
                "fixed_feedback": [row["game_id"] for row in labeled],
                "holdout_relevance": dict.fromkeys(held.intersection(positives), 1),
            })
        rotations.append({
            "id": f"dev{number}", "evaluation_ids": candidates,
            "development_query_ids": available, "profiles": personas,
        })
    return rotations


def build_systems(catalog, features, dictionary, settings):
    # M4 also loses those blocks in query distance and committee votes.
    masked = [{**row, "scores": {}, "scores_by_group": {}} for row in features]
    systems = {}
    for name in settings["models"]:
        rows = features if name == "M6" else masked
        model = RecommendationEngine(catalog, rows, source_tags=dictionary, model=name)
        if not model.blocks["semantic"].known.any() or not model.blocks["source_tags"].known.any():
            raise ValueError("Для сравнения M4 и M6 нужны семантические векторы и исходные теги")
        systems[name] = (model, CatalogMeasures(model, catalog, rows))
    # Novelty and all other outcomes use the same measurement features for both models.
    return systems, systems["M6"][1]


def parameters(settings, weights):
    return AdaptiveParameters(
        tuple(weights), settings["early_reactions"], settings["shown_diversity_threshold"],
        settings["uncertainty_threshold"], settings["phase_boost"],
    )


def simulate(system, measures, persona, candidates, settings, policy, seed, weights, quality_cache):
    engine, query_measures = system
    if policy in STRATEGIES:
        explorer = Explorer(
            engine, query_measures, seed=seed, floor_ratio=settings["relevance_floor_ratio"],
            hybrid_relevance=settings["stage4_hybrid_relevance"],
        )

        def choose(profile, shown):
            return explorer.choose(profile, persona["query"], shown, policy)
    else:
        explorer = ObjectiveExplorer(
            engine, query_measures, parameters(settings, weights), adaptive=policy == "adaptive",
            floor_ratio=settings["relevance_floor_ratio"],
        )

        def choose(profile, shown):
            return explorer.choose(profile, persona["query"], shown)

    shown = [persona["fixed_feedback"][0]]
    likes = set(persona["query_likes"])
    excluded = set(engine.game_ids) - set(candidates)
    steps = []
    stopped = False
    for turn in range(1, settings["budget"] + 1):
        choice = None
        game_id = shown[0] if turn == 1 else None
        state = user_state(persona, shown)
        if turn > 1 and not stopped:
            choice = choose(state, shown)
            if choice is None:
                stopped = True
            else:
                game_id = choice.game_id
                if game_id not in persona["query"]:
                    raise RuntimeError("Выбор вышел за пределы query")
                if game_id in candidates or game_id in shown:
                    raise RuntimeError("Выбор попал в оценочный пул или повторил показ")
                shown.append(game_id)
                state = user_state(persona, shown)
        cache_key = (engine.model, tuple(candidates), persona["id"], tuple(sorted(shown)))
        if cache_key not in quality_cache:
            order = [row["game_id"] for row in engine.rank(state, excluded, limit=K)]
            quality = measures.metrics(
                order, candidates, persona["holdout_relevance"], persona["reference_genres"], shown
            )
            quality_cache[cache_key] = {key: quality[key] for key in (*OBJECTIVE_METRICS, "top_5")}
        steps.append({
            "turn": turn, "query_game": game_id, "like": game_id in likes if game_id is not None else None,
            "answered": len(shown), "phase": getattr(choice, "phase", policy) if choice else None,
            "selection": asdict(choice) if choice else None,
            **quality_cache[cache_key],
        })
    positives = sum(step["like"] is True for step in steps[1:])
    queries = len(shown) - 1
    return {
        "model": engine.model, "profile": persona["id"], "policy": policy, "seed": seed,
        "mean_ndcg_at_5": mean(row["ndcg_at_5"] for row in steps),
        **{key: steps[-1][key] for key in OBJECTIVE_METRICS},
        "positive_query_share": positives / queries if queries else None,
        "positive_query_yield": positives / (settings["budget"] - 1),
        "answered": len(shown),
        "steps": steps,
    }


def metric_means(rows, keys):
    result = {}
    for key in keys:
        seen = [row[key] for row in rows if row[key] is not None]
        result[key] = mean(seen) if seen else None
    return result


def weight_grid(settings):
    units = settings["grid_units"]
    choices = [
        (a / units, b / units, (units - a - b) / units)
        for a in range(units + 1) for b in range(units - a + 1)
    ]
    return list(dict.fromkeys(choices + [tuple(value) for value in settings["extra_weights"]]))


def is_dominated(row, rows):
    keys = ("mean_ndcg_at_5", "positive_query_yield")
    return any(all(other[k] >= row[k] - 1e-12 for k in keys) and
               any(other[k] > row[k] + 1e-12 for k in keys) for other in rows)


def objective(row, settings):
    coeffs = settings["development_objective"]
    return coeffs["mean_ndcg"] * row["mean_ndcg_at_5"] + coeffs["positive_query_yield"] * row["positive_query_yield"]


def winner(rows, settings):
    return max(rows, key=lambda row: (
        round(objective(row, settings), 12), *row["weights"],
    ))


def tune(catalog, features, dictionary, protocol, settings):
    folds = development_protocols(catalog, protocol, settings)
    allowed = set(protocol["splits"]["feedback"]) | set(protocol["splits"]["development"])
    development = [game for game in catalog if game["game_id"] in allowed]
    systems, measures = build_systems(development, features, dictionary, settings)
    quality_cache = {}
    summaries, by_profile = [], {}
    for weights in weight_grid(settings):
        for policy in ("adaptive", "static_mix"):
            runs = [
                simulate(system, measures, persona, fold["evaluation_ids"], settings,
                         policy, settings["seeds"][0], weights, quality_cache)
                for system in systems.values() for fold in folds for persona in fold["profiles"]
            ]
            row = {"policy": policy, "weights": weights, **metric_means(runs, RUN_METRICS),
                   "complete": sum(run["answered"] == settings["budget"] for run in runs), "runs": len(runs)}
            row["objective"] = objective(row, settings)
            key = (policy, weights)
            by_profile[key] = {
                profile["id"]: metric_means([run for run in runs if run["profile"] == profile["id"]], RUN_METRICS)
                for profile in protocol["profiles"]
            }
            summaries.append(row)
    for row in summaries:
        row["pareto"] = not is_dominated(row, summaries)
    dynamic = [row for row in summaries if row["policy"] == "adaptive"]
    selected = winner(dynamic, settings)
    without_one = {}
    for omitted in protocol["profiles"]:
        projected = []
        for row in dynamic:
            partial = by_profile[row["policy"], row["weights"]]
            estimates = metric_means([value for key, value in partial.items() if key != omitted["id"]], RUN_METRICS)
            projected.append({**row, **estimates})
        choice = winner(projected, settings)
        without_one[omitted["id"]] = {"weights": choice["weights"], "objective": objective(choice, settings)}
    return {
        "selected": selected,
        "best_static_on_development": winner([row for row in summaries if row["policy"] == "static_mix"], settings),
        "grid": summaries,
        "folds": [{key: fold[key] for key in ("id", "evaluation_ids", "development_query_ids")} for fold in folds],
        "selected_per_profile": by_profile[selected["policy"], selected["weights"]],
        "leave_one_profile_out": without_one,
    }


def summarize(runs):
    by_policy, by_profile, by_step = defaultdict(list), defaultdict(list), defaultdict(list)
    for run in runs:
        key = run["model"], run["policy"]
        by_policy[key].append(run)
        by_profile[*key, run["profile"]].append(run)
        for row in run["steps"]:
            by_step[*key, row["turn"]].append(row)

    def grouped(groups, names, metrics):
        return [
            {**dict(zip(names, key, strict=True)), "runs": len(rows), **metric_means(rows, metrics)}
            for key, rows in groups.items()
        ]

    summary = grouped(by_policy, ("model", "policy"), RUN_METRICS)
    for row in summary:
        traces = by_policy[row["model"], row["policy"]]
        row["complete"] = sum(run["answered"] == len(run["steps"]) for run in traces)
        row["phase_counts"] = dict(Counter(
            step["phase"] for run in traces for step in run["steps"] if step["phase"] is not None
        ))
    return {
        "summary": summary,
        "profiles": grouped(by_profile, ("model", "policy", "profile"), RUN_METRICS),
        "curve": grouped(by_step, ("model", "policy", "turn"), (*OBJECTIVE_METRICS, "answered")),
    }


def source_status(holdout):
    stage4 = ROOT / "data/experiments/stage4"
    previous = set().union(*(
        read_json(folder / "exploration_results.json")["holdout"] for folder in (stage4, stage4 / "extended")
    ))
    return "exploratory_seen_holdout" if set(holdout) & previous else "no_reused_holdout_ids"


def evaluate(catalog, features, dictionary, benchmark, settings, weights):
    protocol = extended_protocol(catalog, benchmark, settings["budget"])
    candidates = validate_benchmark(catalog, protocol, settings["budget"])
    systems, measures = build_systems(catalog, features, dictionary, settings)
    quality_cache = {}
    runs = [
        simulate(system, measures, persona, candidates, settings, policy, seed, weights, quality_cache)
        for system in systems.values() for persona in protocol["profiles"]
        for policy in POLICIES for seed in settings["seeds"]
    ]
    return runs, {
        "benchmark": protocol["name"], "evaluation_status": source_status(candidates),
        "synthetic": all(game.get("synthetic") is True for game in catalog),
        "holdout": candidates, "weights": weights, "budget": settings["budget"], "seeds": settings["seeds"],
        "checkpoints": settings["checkpoints"], **summarize(runs),
    }


def write_table(path, rows):
    rows = [{key: "|".join(map(str, value)) if isinstance(value, (tuple, list)) else value
             for key, value in row.items() if not isinstance(value, dict)} for row in rows]
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, result):
    path.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("tune", "evaluate"))
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--features", required=True, type=Path)
    parser.add_argument("--benchmark", required=True, type=Path, help="выход валидатора Data Engineering")
    parser.add_argument("--source-tags", type=Path)
    parser.add_argument("--settings", type=Path, default=ROOT / "data/fixtures/adaptive_exploration_protocol.json")
    parser.add_argument("--selection", type=Path, help="зафиксированный выбор весов из команды tune")
    parser.add_argument("--output", type=Path, default=ROOT / "data/experiments/stage5")
    args = parser.parse_args()
    settings, catalog, benchmark = map(read_json, (args.settings, args.catalog, args.benchmark))
    if digest(args.catalog) != benchmark.get("catalog_sha256"):
        parser.error("Каталог отличается от снимка benchmark")
    if benchmark.get("synthetic") is True and any(game.get("synthetic") is not True for game in catalog):
        parser.error("Режим benchmark требует синтетические карточки")
    if args.phase == "evaluate" and args.selection is None:
        parser.error("Сначала выполните tune и передайте --selection")
    features = read_jsonl(args.features)
    if {game["game_id"] for game in catalog} != {row["game_id"] for row in features}:
        parser.error("JSONL признаков должен покрывать ровно каталог эксперимента")
    dictionary = read_source_tags(args.source_tags) if args.source_tags else None
    provenance = {
        key: digest(getattr(args, key)) for key in ("catalog", "features", "benchmark", "settings", "source_tags")
        if getattr(args, key) is not None
    }
    provenance["ranking_config"] = digest(ROOT / "src/recommender/models.json")
    args.output.mkdir(parents=True, exist_ok=True)
    if args.phase == "tune":
        result = tune(catalog, features, dictionary, benchmark, settings)
        write_json(args.output / "development.json", {**result, "provenance": provenance})
        write_table(args.output / "development.csv", result["grid"])
        write_json(args.output / "selected_weights.json", {
            "phase": "development_only", "weights": result["selected"]["weights"],
            "objective": result["selected"]["objective"], "provenance": provenance,
        })
        print(json.dumps(result["selected"], ensure_ascii=False))
    else:
        selection = read_json(args.selection)
        if (selection["phase"] != "development_only"
            or any(selection["provenance"][key] != provenance[key] for key in ("settings", "ranking_config"))):
            parser.error("Выбор весов должен соответствовать зафиксированной конфигурации development")
        if selection["provenance"]["catalog"] == provenance["catalog"] and any(
            selection["provenance"][key] != provenance[key] for key in ("benchmark", "features")
        ):
            parser.error("Разметка или признаки текущего каталога изменились после development")
        runs, result = evaluate(catalog, features, dictionary, benchmark, settings, selection["weights"])
        result["provenance"] = {**provenance, "selection": digest(args.selection)}
        write_json(args.output / "exploratory.json", result)
        write_table(args.output / "by_profile.csv", result["profiles"])
        write_table(args.output / "learning_curve.csv", result["curve"])
        write_table(args.output / "summary.csv", result["summary"])
        with (args.output / "episodes.jsonl").open("w", encoding="utf-8") as output:
            for run in runs:
                output.write(json.dumps(run, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        print(result["evaluation_status"], len(runs), "episodes")


if __name__ == "__main__":
    main()
