import argparse
import csv
import json
import platform
import subprocess
from pathlib import Path
from math import log2
from statistics import median
from timeit import repeat

from src.api.artifacts import load_artifacts
from src.api.catalog import Catalog, default_catalog_path
from src.recommender.engine import RecommendationEngine

K = 5
FEEDBACK = {"dev-001", "dev-002", "dev-005", "dev-017", "dev-030"}
CASES = (
    (
        "Без жанров",
        {"genres": [], "likes": ["dev-017"], "dislikes": ["dev-005"]},
        {"dev-018", "dev-019", "dev-020", "dev-026", "dev-028"},
    ),
    (
        "Головоломки",
        {"genres": ["puzzles"], "likes": ["dev-002"], "dislikes": ["dev-030"]},
        {"dev-003", "dev-004", "dev-031"},
    ),
    (
        "Гонки",
        {"genres": ["race"], "likes": ["dev-005"], "dislikes": ["dev-002"]},
        {"dev-006", "dev-007", "dev-008"},
    ),
)


def quality(order, relevant):
    hits = [int(game in relevant) for game in order]
    dcg = sum(hit / log2(i + 2) for i, hit in enumerate(hits))
    ideal = sum(1 / log2(i + 2) for i in range(min(len(relevant), K)))
    return {"precision_at_5": sum(hits) / K, "recall_at_5": sum(hits) / len(relevant),
            "ndcg_at_5": dcg / ideal, "mrr_at_5": next((1 / (i + 1) for i, hit in enumerate(hits) if hit), 0.0)}


def median_microseconds(rank):
    runs = 150
    return 1_000_000 * median(repeat(rank, number=runs, repeat=5)) / runs


def main():
    parser = argparse.ArgumentParser(description="Reproduce fixed-pool synthetic product benchmark")
    parser.add_argument("--output", type=Path, help="Directory for JSON/CSV results")
    args = parser.parse_args()
    catalog = Catalog(default_catalog_path())
    artifacts = load_artifacts(catalog)
    if not catalog.synthetic or not artifacts.rows or not FEEDBACK <= catalog.games.keys():
        raise SystemExit("Оценка предназначена для синтетического каталога из work/data с признаком для каждого ID.")
    baseline = RecommendationEngine(catalog.rows)
    enriched = RecommendationEngine(catalog.rows, artifacts.engine_rows())
    candidates = [game_id for game_id in catalog.games if game_id not in FEEDBACK]
    candidate_set = set(candidates)
    if len(candidates) < K or len(CASES) < 3:
        raise ValueError("Too few candidates or profiles")
    for _, profile, relevant in CASES:
        if not (set(profile["likes"]) | set(profile["dislikes"])) <= FEEDBACK or not relevant <= candidate_set:
            raise ValueError("Feedback and holdout labels overlap or refer to unknown games")
    def fixed_rank():
        return [game_id for game_id in catalog.games if game_id not in FEEDBACK][:K]
    fixed_order = fixed_rank()

    print(f"Синтетический каталог. ID каталога: {len(catalog.games)}, строки признаков: {len(artifacts.rows)}.")
    print(f"{'Профиль':<16} {'Порядок':>10} {'TF-IDF':>10} {'Полная':>12} {'TF-IDF, мкс':>14} {'Полная, мкс':>14}")
    results = []
    details = []
    for name, profile, relevant in CASES:
        def baseline_rank():
            return [row["game_id"] for row in baseline.rank(profile, FEEDBACK, limit=K)]

        def enriched_rank():
            return [row["game_id"] for row in enriched.rank(profile, FEEDBACK, limit=K)]

        orders = (fixed_order, baseline_rank(), enriched_rank())
        if any(len(order) != K or len(set(order)) != K or not set(order) <= candidate_set for order in orders):
            raise ValueError("Ranker changed the common candidate pool")
        scores = [len(relevant.intersection(games)) / K for games in orders]
        timings = [median_microseconds(rank) for rank in (fixed_rank, baseline_rank, enriched_rank)]
        results.append(scores)
        details.append({"profile": name, "feedback": profile, "relevant_holdout_ids": sorted(relevant),
                        "models": [{"model": model, "top_k": order, **quality(order, relevant), "median_us": elapsed}
                                   for model, order, score, elapsed in zip(("fixed", "tfidf_genres", "enriched"),
                                                                           orders, scores, timings, strict=True)]})
        print(
            f"{name:<16} {scores[0]:>10.2f} {scores[1]:>10.2f} {scores[2]:>12.2f}"
            f" {timings[1]:>14.1f} {timings[2]:>14.1f}"
        )
    average = [sum(values) / len(CASES) for values in zip(*results, strict=True)]
    print(f"{'Среднее':<16} {average[0]:>10.2f} {average[1]:>10.2f} {average[2]:>12.2f}")

    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        git = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
        report = {"synthetic": True, "simulated_reactions": True, "holdout_previously_used": True,
                  "note": "Historical synthetic labels, not an independent real-user holdout; catalog features are available at inference.",
                  "commit": git.stdout.strip() if git.returncode == 0 else None,
                  "python": platform.python_version(), "platform": platform.platform(),
                  "machine": platform.machine(), "k": K, "feedback_excluded": sorted(FEEDBACK),
                  "candidate_ids": candidates, "catalog_games": len(catalog.games), "profile_count": len(details), "holdout_source": "historical synthetic relevance labels", "profiles": details,
                  "mean_quality": {model: {key: sum(c["models"][i][key] for c in details)/len(details) for key in ("precision_at_5","recall_at_5","ndcg_at_5","mrr_at_5")} for i,model in enumerate(("fixed","tfidf_genres","enriched"))},
                  "mean_precision_at_5": dict(zip(("fixed", "tfidf_genres", "enriched"), average, strict=True)),
                  "latency_method": "median of five batches of 150 warm rank calls; microseconds per call"}
        (args.output / "product_benchmark.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        with (args.output / "product_benchmark.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["profile", "model", "precision_at_5", "recall_at_5", "ndcg_at_5", "mrr_at_5", "median_us", "top_k"])
            for case in details:
                for model in case["models"]:
                    writer.writerow([case["profile"], model["model"], model["precision_at_5"],
                                     model["recall_at_5"], model["ndcg_at_5"], model["mrr_at_5"], model["median_us"], json.dumps(model["top_k"])])


if __name__ == "__main__":
    main()
