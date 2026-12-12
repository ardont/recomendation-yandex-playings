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


def median_microseconds(rank):
    runs = 150
    return 1_000_000 * median(repeat(rank, number=runs, repeat=5)) / runs


def main():
    catalog = Catalog(default_catalog_path())
    artifacts = load_artifacts(catalog)
    if not catalog.synthetic or not artifacts.rows or not FEEDBACK <= catalog.games.keys():
        raise SystemExit("Оценка предназначена для синтетического каталога из work/data с признаком для каждого ID.")
    baseline = RecommendationEngine(catalog.rows)
    enriched = RecommendationEngine(catalog.rows, [row.model_dump() for row in artifacts.rows])
    fixed_order = [game_id for game_id in catalog.games if game_id not in FEEDBACK][:K]

    print(f"Синтетический каталог. ID каталога: {len(catalog.games)}, строки признаков: {len(artifacts.rows)}.")
    print(f"{'Профиль':<16} {'Порядок':>10} {'TF-IDF':>10} {'+Таксономия':>12} {'TF-IDF, мкс':>14} {'+Такс., мкс':>14}")
    results = []
    for name, profile, relevant in CASES:
        def baseline_rank():
            return [row["game_id"] for row in baseline.rank(profile, FEEDBACK, limit=K)]

        def enriched_rank():
            return [row["game_id"] for row in enriched.rank(profile, FEEDBACK, limit=K)]

        scores = [len(relevant.intersection(games)) / K for games in (fixed_order, baseline_rank(), enriched_rank())]
        results.append(scores)
        print(
            f"{name:<16} {scores[0]:>10.2f} {scores[1]:>10.2f} {scores[2]:>12.2f}"
            f" {median_microseconds(baseline_rank):>14.1f} {median_microseconds(enriched_rank):>14.1f}"
        )
    average = [sum(values) / len(CASES) for values in zip(*results, strict=True)]
    print(f"{'Среднее':<16} {average[0]:>10.2f} {average[1]:>10.2f} {average[2]:>12.2f}")


if __name__ == "__main__":
    main()
