from statistics import median
from timeit import repeat

from src.api.catalog import FIXTURES, Catalog
from src.api.ranking import GenreStub

K = 5
FEEDBACK = {"sky-post", "lamplight", "neon-turn", "kite-course"}
CASES = (
    (
        "Без жанров",
        {"genres": [], "likes": ["sky-post"], "dislikes": ["neon-turn"]},
        {"fog-beacons", "ember-path", "museum-moth", "desert-waypoints"},
    ),
    (
        "Головоломки",
        {"genres": ["puzzles"], "likes": ["lamplight"], "dislikes": ["sky-post"]},
        {
            "fog-beacons", "star-workshop", "tram-switches", "paper-tower", "museum-moth",
            "city-mosaic", "clockwork-cats", "gallery-sound", "marble-aqueduct",
        },
    ),
    (
        "Гонки",
        {"genres": ["race"], "likes": ["neon-turn"], "dislikes": ["kite-course"]},
        {"salt-flats", "ice-slalom", "ridge-relay", "drift-buoys", "canyon-carts"},
    ),
)


def fixed_order(game_ids, excluded_ids, limit):
    return [game_id for game_id in game_ids if game_id not in excluded_ids][:limit]


def median_microseconds(rank):
    runs = 500
    return 1_000_000 * median(repeat(rank, number=runs, repeat=5)) / runs


def main():
    catalog = Catalog(FIXTURES / "product_catalog.json")
    engine = GenreStub(catalog.rows)
    print("Синтетические фикстуры. Precision@5 и задержка ранжирования на CPU.")
    print(f"{'Профиль':<16} {'Fixed P@5':>10} {'Stub P@5':>10} {'Fixed, мкс':>12} {'Stub, мкс':>12}")
    fixed_scores, stub_scores = [], []
    for name, profile, relevant in CASES:
        def fixed():
            return fixed_order(catalog.games, FEEDBACK, K)

        def stub():
            return [item["game_id"] for item in engine.rank(profile, FEEDBACK, limit=K)]

        fixed_score = len(relevant.intersection(fixed())) / K
        stub_score = len(relevant.intersection(stub())) / K
        fixed_scores.append(fixed_score)
        stub_scores.append(stub_score)
        print(
            f"{name:<16} {fixed_score:>10.2f} {stub_score:>10.2f}"
            f" {median_microseconds(fixed):>12.1f} {median_microseconds(stub):>12.1f}"
        )
    print(f"{'Среднее':<16} {sum(fixed_scores) / len(CASES):>10.2f} {sum(stub_scores) / len(CASES):>10.2f}")

    before = engine.rank({"genres": [], "likes": [], "dislikes": []}, {"sky-post"}, limit=K)
    after = engine.rank({"genres": [], "likes": ["sky-post"], "dislikes": []}, {"sky-post"}, limit=K)
    before_position = [item["game_id"] for item in before].index("greenhouse") + 1
    after_item = next(item for item in after if item["game_id"] == "greenhouse")
    print(f"Сад под стеклом · {before_position} → {after.index(after_item) + 1} · {after_item['reasons'][0]}")


if __name__ == "__main__":
    main()
