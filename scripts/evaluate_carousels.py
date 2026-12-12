"""Replay Stage 6 carousel ablations against the frozen Data Engineering labels."""

import argparse
import csv
import hashlib
import json
import platform
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import mean, median
from time import perf_counter_ns

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.recommender.carousel_discovery import advance, discover_candidates, promotion_check
from src.recommender.carousel_evidence import context_values
from src.recommender.carousel_exploration import (
    STRATEGIES, STAGE5_PARAMETERS, ExplorationCarouselRanker, exploration_definitions,
)
from src.recommender.carousels import CarouselRanker
from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json, read_jsonl
from src.recommender.metrics import CatalogMeasures


MODELS = {
    "M0": "Фиксированный порядок каталога",
    "M1": "Единая персональная выдача",
    "M2": "Тематические ленты в фиксированном порядке",
    "M3": "Независимое ранжирование игр в лентах",
    "M4": "Независимое ранжирование игр и лент",
}
BUDGET, ROWS, PER_ROW, QUERY_BUDGET = 10, 6, 5, 5
INTENTS = {
    "deduction": {"goal": "think"}, "logistics": {"goal": "plan"}, "steering": {"goal": "reaction"},
    "collection": {"goal": "collect"}, "craft": {"goal": "create"}, "rhythm": {"goal": "reaction"},
    "exploration": {"goal": "explore"}, "cooperation": {"theme": "tag:кооперация"},
}
AGGREGATE = ("precision_at_5", "ndcg_at_5", "recall_at_5", "intra_list_diversity", "success_at_5",
             "success_at_10", "restricted_first_relevant", "relevant_cross_genre", "fallback_cards")
DATA_COMMIT = "dc66ede0d7cefe0c18fd9621ea4e8faed9367cbb"


@dataclass(frozen=True)
class Case:
    case_id: str
    target: str
    profile: dict
    session: dict
    context: dict
    reference_genres: list


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(catalog, splits_doc, profiles_doc):
    ids = {game["game_id"] for game in catalog}
    scopes = {name: set(games) for name, games in splits_doc["splits"].items()}
    if (len(ids) != len(catalog) or scopes.keys() != {"feedback", "development", "holdout"}
        or set().union(*scopes.values()) != ids or sum(map(len, scopes.values())) != len(ids)
        or any(len(scopes[name]) != len(rows) for name, rows in splits_doc["splits"].items())
        or min(len(scopes[name]) for name in ("development", "holdout")) < BUDGET):
        raise ValueError("Разбиение должно однозначно и полностью покрывать каталог")
    profiles = {row["id"]: row for row in profiles_doc["profiles"]}
    if len(profiles) != len(profiles_doc["profiles"]) or len(profiles) < 3:
        raise ValueError("Нужно минимум три профиля со стабильными уникальными ID")
    for profile in profiles.values():
        reactions = profile["feedback"]
        if (len(reactions) < 5 or len({row["game_id"] for row in reactions}) != len(reactions)
            or any(row["game_id"] not in scopes["feedback"] or row["reaction"] not in ("like", "dislike")
                   for row in reactions)):
            raise ValueError(f"{profile['id']}: реакции должны быть уникальными и из feedback")
        for split in ("development", "holdout"):
            if not set(profile["relevant"][split]) <= scopes[split]:
                raise ValueError(f"{profile['id']}: релевантные игры вышли за границы {split}")
    return scopes, profiles


def preference(profile, count):
    return {"genres": list(profile["genres"]), **{
        f"{reaction}s": [item["game_id"] for item in profile["feedback"][:count] if item["reaction"] == reaction]
        for reaction in ("like", "dislike")
    }}


def experiment_cases(splits_doc, profiles):
    cases = [Case(profile_id, profile_id, preference(persona, 5), {}, INTENTS.get(profile_id, {}),
                  persona["reference_genres"]) for profile_id, persona in profiles.items()]
    for scenario in splits_doc.get("scenarios", ()):
        if scenario.get("id") != "rhythm-to-quiet-collection":
            continue
        phases = {row["phase"]: row for row in scenario["phases"]}
        long, local = profiles[phases["before"]["profile_id"]], profiles[phases["during"]["profile_id"]]
        for name, phase in phases.items():
            target = local if name == "during" else long
            context = {"goal": "collect", "mood": scenario["context"]["mood"]} if name == "during" else {}
            session = preference(local, phase["feedback_prefix"]) if name == "during" else {}
            count = phases["before"]["feedback_prefix"] if session else phase["feedback_prefix"]
            cases.append(Case(f"session-{name}", target["id"], preference(long, count), session,
                              context, target["reference_genres"]))
    return cases


def flatten(rows, candidates):
    """Spend one impression per first occurrence in row-major order across cards."""
    allowed = set(candidates)
    surfaced = {}
    for row in rows:
        for item in row["items"]:
            game = item["game_id"]
            if game not in allowed:
                raise ValueError(f"{game}: карточка за пределами общего пула")
            surfaced.setdefault(game, row["feed_id"])
    distinct = list(surfaced)[:BUDGET]
    missing = BUDGET - len(distinct)
    if missing:
        distinct += [game for game in candidates if game not in surfaced][:missing]
    return distinct, [surfaced.get(game) for game in distinct], missing


def recommend(model, engine, ranker, case, candidates, excluded):
    if model == "M0":
        return candidates[:BUDGET], [], 0
    if model == "M1":
        ranked = engine.rank_details(case.profile, excluded, limit=len(candidates), session=case.session)
        topics, _ = context_values(case.context)
        if topics:
            ranked.sort(key=lambda row: -(
                row["score"] + engine.config["query_weight"] * mean(
                    ranker.evidence.match(engine.positions[row["game_id"]], topic) for topic in topics
                )
            ))
        return [row["game_id"] for row in ranked[:BUDGET]], [], 0
    if model == "M4":
        rows = ranker.rank(case.profile, case.session, excluded, case.context, limit_rows=ROWS, limit_items=PER_ROW)
    else:
        rows = ranker._rank(case.profile, case.session, excluded, case.context, None, ROWS, PER_ROW,
                            independent=model == "M3", personalize_rows=False)
    return flatten(rows, candidates)


def metrics(measures, ranking, candidates, relevance, reference, fallback):
    if len(ranking) != BUDGET or len(set(ranking)) != BUDGET or not set(ranking) <= set(candidates):
        raise ValueError("Модели должны получить одинаковый бюджет уникальных карточек")
    first = next((i for i, game in enumerate(ranking, 1) if game in relevance), None)
    scores = measures.metrics(ranking, candidates, dict.fromkeys(relevance, 1), reference, ())
    take = {key: scores[key] for key in ("precision_at_5", "ndcg_at_5", "recall_at_5", "intra_list_diversity",
                                        "diversity_observed_pairs", "relevant_cross_genre", "cross_genre_ids")}
    return {**take, "first_relevant_impression": first, "censored": first is None,
            "restricted_first_relevant": first if first is not None else BUDGET,
            "success_at_5": int(first is not None and first <= 5), "success_at_10": int(first is not None),
            "fallback_cards": fallback, "top_10": ranking, "relevant_ids": [game for game in ranking if game in relevance]}


def compare(engine, ranker, measures, cases, profiles, candidates, repeats):
    excluded = set(engine.game_ids) - set(candidates)
    runs = []
    for case in cases:
        relevance = profiles[case.target]["relevant"]["holdout"]
        for model in MODELS:
            ranking, feeds, fallback = recommend(model, engine, ranker, case, candidates, excluded)
            latencies = []
            for _ in range(repeats):
                start = perf_counter_ns()
                recommend(model, engine, ranker, case, candidates, excluded)
                latencies.append((perf_counter_ns() - start) / 1e6)
            runs.append({"case": case.case_id, "target": case.target, "model": model,
                         "latency_p50_ms": median(latencies), "latency_p95_ms": float(np.percentile(latencies, 95)),
                         "source_feeds": feeds, **metrics(measures, ranking, candidates, relevance,
                                                         case.reference_genres, fallback)})
    return runs


def summarize(runs, candidates):
    return {
        model: {
            **{metric: mean(values) if (values := [row[metric] for row in rows if row[metric] is not None]) else None
               for metric in AGGREGATE},
            "first_relevant_when_found": mean(hits) if (hits := [row["first_relevant_impression"] for row in rows
                                                                if not row["censored"]]) else None,
            "censored_profiles": sum(row["censored"] for row in rows),
            "catalog_coverage": len({game for row in rows for game in row["top_10"]}) / len(candidates),
            "latency_p50_ms": median(row["latency_p50_ms"] for row in rows),
            "latency_p95_ms": median(row["latency_p95_ms"] for row in rows),
        }
        for model in MODELS if (rows := [row for row in runs if row["model"] == model])
    }


def paired_results(runs):
    paired = []
    per_case = {(row["case"], row["model"]): row for row in runs}
    for case in dict.fromkeys(key[0] for key in per_case):
        for model, baseline in (("M3", "M2"), ("M4", "M3"), ("M4", "M1"), ("M1", "M0")):
            left, right = per_case[case, model], per_case[case, baseline]
            paired.append({"case": case, "comparison": f"{model}-{baseline}", **{
                key: left[key] - right[key] if left[key] is not None and right[key] is not None else None
                for key in AGGREGATE
            }})
    return paired


def within_rows(ranker, measures, cases, profiles, candidates):
    """Isolate local ranking from row order and inter-row repeat allocation."""
    excluded = set(ranker.engine.game_ids) - set(candidates)
    results = []
    for case in cases:
        relevance = dict.fromkeys(profiles[case.target]["relevant"]["holdout"], 1)
        request = ranker._request(case.profile, case.session, excluded, case.context)
        for definition in ranker.definitions:
            ranked = ranker._build(definition, request, None, PER_ROW)
            if not ranked:
                continue
            local = [row["game_id"] for row in ranked.items]
            fixed = sorted(local, key=ranker.engine.positions.__getitem__)
            orderings = {}
            for name, ids in (("fixed", fixed), ("ranked", local)):
                scores = measures.metrics(ids, local, relevance, case.reference_genres, ())
                orderings.update({f"{name}_{key}": scores[key] for key in ("precision_at_5", "ndcg_at_5")})
            results.append({"case": case.case_id, "feed_id": definition.feed_id, "eligible": len(local),
                            "relevant_eligible": sum(game in relevance for game in local), **orderings})
    return results


def exploration_replay(engine, base, measures, profiles, scopes, candidates):
    policies = {"relevance": base, **{
        name: ExplorationCarouselRanker(engine, exploration_definitions(name)) for name in STRATEGIES
    }}
    excluded = set(engine.game_ids) - set(candidates)
    query_excluded = set(engine.game_ids) - scopes["development"]
    runs = []
    for profile_id, persona in profiles.items():
        context = INTENTS.get(profile_id, {})
        initial = preference(persona, 1)
        holdout = persona["relevant"]["holdout"]
        teacher = persona["relevant"]["development"]

        def observe(profile):
            case = Case(profile_id, profile_id, profile, {}, context, persona["reference_genres"])
            ranking, _, fallback = recommend("M4", engine, base, case, candidates, excluded)
            return metrics(measures, ranking, candidates, holdout, case.reference_genres, fallback)

        before = observe(initial)
        for strategy, policy in policies.items():
            profile = {key: list(values) for key, values in initial.items()}
            queries, elapsed = [], []
            for _ in range(QUERY_BUDGET):
                start = perf_counter_ns()
                row = policy.rank_feed("surprise", profile, {}, query_excluded, context, limit_items=1)
                if row is None:
                    row = base.rank_feed("for-you", profile, {}, query_excluded, context, limit_items=1)
                elapsed.append((perf_counter_ns() - start) / 1e6)
                if row is None:
                    raise ValueError("Исчерпан общий пул при фиксированном бюджете симуляции")
                item = row["items"][0]
                game = item["game_id"]
                positive = game in teacher
                profile["likes" if positive else "dislikes"].append(game)
                queries.append({"game_id": game, "simulated_like": positive, "feed_id": row["feed_id"],
                                "exploration": item["diagnostics"].get("exploration")})
            after = observe(profile)
            positive = sum(query["simulated_like"] for query in queries)
            runs.append({"profile": profile_id, "strategy": strategy, "requested_budget": QUERY_BUDGET,
                         "shown": len(queries), "simulated_likes": positive,
                         "fallback_cards": sum(query["feed_id"] != "surprise" for query in queries),
                         "selected_exploratory": sum(query["exploration"] is not None for query in queries),
                         "ndcg_before": before["ndcg_at_5"], "ndcg_after": after["ndcg_at_5"],
                         "delta_ndcg": after["ndcg_at_5"] - before["ndcg_at_5"],
                         "precision_before": before["precision_at_5"], "precision_after": after["precision_at_5"],
                         "query_latency_p50_ms": median(elapsed), "queries": queries})
    summary = {}
    for name in policies:
        rows = [row for row in runs if row["strategy"] == name]
        shown = sum(row["shown"] for row in rows)
        summary[name] = {"shown": shown, "positive_rate": sum(row["simulated_likes"] for row in rows) / shown
                         if shown else None,
                         **{key: mean(row[key] for row in rows) for key in ("delta_ndcg", "ndcg_after", "precision_after")},
                         "boosted_shown": sum(row["selected_exploratory"] for row in rows),
                         "fallback_cards": sum(row["fallback_cards"] for row in rows),
                         "query_latency_p50_ms": median(row["query_latency_p50_ms"] for row in rows)}
    return {"simulated": True, "query_shelf": "surprise", "adaptive_parameters": asdict(STAGE5_PARAMETERS),
            "runs": runs, "summary": summary}


def evaluate_discovery(ranker, profiles, scopes, synthetic):
    proposals = discover_candidates(ranker, scopes["development"], synthetic_demo=synthetic)
    results = []
    for candidate in proposals:
        hits = {}
        rule = candidate.definition.filters["all_features"]
        for split in ("development", "holdout"):
            matching = {game for game in scopes[split] if all(
                ranker.evidence.match(ranker.engine.positions[game], key) > 0 for key in rule
            )}
            hits[split] = {"matched_games": len(matching), "by_profile": {
                profile_id: len(matching & set(persona["relevant"][split])) / len(matching) if matching else None
                for profile_id, persona in profiles.items()
            }}
        target = max(profiles, key=lambda profile_id: hits["development"]["by_profile"][profile_id])
        experimental = advance(candidate, approved=True)
        results.append({**asdict(candidate), "development_target": target, "relevance": hits,
                        "demo_review_status": experimental.definition.lifecycle,
                        "promotion_check_without_telemetry": promotion_check(experimental)})
    return results


def save_csv(path, rows):
    if not rows:
        return
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", required=True, type=Path)
    parser.add_argument("--features", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--latency-repeats", type=int, default=20)
    args = parser.parse_args()
    if args.latency_repeats < 1:
        parser.error("--latency-repeats должен быть положительным")

    files = {name: args.benchmark / f"{name}.json" for name in ("catalog", "splits", "profiles")}
    hashes = {name: digest(path) for name, path in {**files, "features": args.features}.items()}
    catalog, splits_doc, profiles_doc = (read_json(files[name]) for name in ("catalog", "splits", "profiles"))
    if (any(doc["catalog_sha256"] != hashes["catalog"] for doc in (splits_doc, profiles_doc))
        or profiles_doc["splits_sha256"] != hashes["splits"]):
        parser.error("Хеши каталога и разбиения не совпадают с зафиксированной разметкой")
    synthetic = all(row.get("synthetic") is True for row in catalog)
    if not synthetic or profiles_doc.get("synthetic") is not True:
        parser.error("Этот replay рассчитан на опубликованный синтетический benchmark")
    scopes, profiles = validate(catalog, splits_doc, profiles_doc)
    features = read_jsonl(args.features)
    if {row["game_id"] for row in features} != {row["game_id"] for row in catalog}:
        parser.error("Список ID в каталоге и подготовленных признаках различается")
    engine = RecommendationEngine(catalog, features)
    ranker, measures = CarouselRanker(engine), CatalogMeasures(engine, catalog, features)
    candidates = [game for game in engine.game_ids if game in scopes["holdout"]]
    cases = experiment_cases(splits_doc, profiles)
    runs = compare(engine, ranker, measures, cases, profiles, candidates, args.latency_repeats)
    summary = summarize([row for row in runs if row["case"] in profiles], candidates)
    paired = paired_results(runs)
    local = within_rows(ranker, measures, cases, profiles, candidates)
    exploration = exploration_replay(engine, ranker, measures, profiles, scopes, candidates)
    args.output.mkdir(parents=True, exist_ok=True)
    save_json(args.output / "results.json", {
        "benchmark": splits_doc["benchmark_id"], "benchmark_commit": DATA_COMMIT, "sha256": hashes,
        "evaluation": "exploratory_seen_ranking_holdout", "synthetic": synthetic, "card_budget": BUDGET,
        "row_budget": ROWS, "items_per_row": PER_ROW, "flatten": "row_major_unique_first",
        "platform": f"{platform.system()}/{platform.machine()}", "python": platform.python_version(),
        "latency_repeats": args.latency_repeats, "candidate_count": len(candidates), "cases": [asdict(c) for c in cases],
        "models": MODELS, "summary": summary, "runs": runs, "paired": paired, "within_rows": local,
    })
    save_json(args.output / "exploration.json", exploration)
    save_json(args.output / "discovery.json", evaluate_discovery(ranker, profiles, scopes, synthetic))
    save_csv(args.output / "summary.csv", [{"model": model, **values} for model, values in summary.items()])
    save_csv(args.output / "by_profile.csv", [
        {key: value for key, value in row.items() if not isinstance(value, list)} for row in runs
    ])
    save_csv(args.output / "paired.csv", paired)
    save_csv(args.output / "within_rows.csv", local)
    save_csv(args.output / "exploration.csv", [
        {key: value for key, value in row.items() if key != "queries"} for row in exploration["runs"]
    ])
    print(f"{len(profiles)} профилей, {len(candidates)} кандидатов, {len(runs)} сравнений → {args.output}")


if __name__ == "__main__":
    main()
