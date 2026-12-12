"""Validate the extended benchmark and optionally assemble the work/ml protocol."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from src.ingestion.catalog import import_catalog


BENCHMARK = Path(__file__).resolve().parents[1] / "data/benchmarks/extended"
SPLITS = ("feedback", "development", "holdout")
K = 5
CONTRAST_KINDS = {
    "same_genre_distinct_mechanics",
    "cross_genre_shared_mechanic",
    "similar_description_distinct_actions",
    "distinct_description_shared_experience",
    "same_setting_distinct_skills",
    "same_mechanic_distinct_pace",
}
SHARED_EXPERIENCE = {
    "cross_genre_shared_mechanic",
    "distinct_description_shared_experience",
    "same_mechanic_distinct_pace",
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _validate_profiles(profiles, pools, genres):
    indexed = {row["id"]: row for row in profiles}
    _require(len(indexed) == len(profiles) >= 8, "expected at least eight distinct profiles")
    summary = {}
    for profile_id, profile in indexed.items():
        _require(
            _text(profile_id) and _text(profile["interest"])
            and all(_text(profile["rules"][key]) for key in ("include", "exclude")),
            f"{profile_id}: missing interest or relevance rule",
        )
        _require(
            profile["reference_genres"] and set(profile["genres"] + profile["reference_genres"]) <= genres,
            f"{profile_id}: unknown or missing reference genres",
        )
        feedback = profile["feedback"]
        reactions = {row["reaction"] for row in feedback}
        feedback_ids = {row["game_id"] for row in feedback}
        _require(
            len(feedback) == len(feedback_ids) >= K and feedback_ids <= pools["feedback"]
            and reactions == {"like", "dislike"} and all(_text(row["reason"]) for row in feedback),
            f"{profile_id}: expected distinct explained likes and dislikes from feedback",
        )
        summary[profile_id] = {}
        for split, min_hard in (("development", 4), ("holdout", 6)):
            relevant = profile["relevant"][split]
            hard = profile["hard_negatives"][split]
            _require(
                (relevant.keys() | hard.keys()) <= pools[split] and relevant.keys().isdisjoint(hard)
                and all(_text(reason) for reason in (*relevant.values(), *hard.values())),
                f"{profile_id}/{split}: inconsistent labeled IDs or missing evidence",
            )
            _require(len(relevant) >= K, f"{profile_id}/{split}: Precision@5 ceiling is below 1")
            _require(len(hard) >= min_hard, f"{profile_id}/{split}: too few hard negatives")
            summary[profile_id][split] = {"positives": len(relevant), "hard_negatives": len(hard)}
    return indexed, summary


def _validate_contrasts(cases, by_id, holdout, profiles):
    _require(
        {case["kind"] for case in cases} == CONTRAST_KINDS
        and len({case["id"] for case in cases}) == len(cases),
        "expected all six contrast kinds and unique contrast IDs",
    )
    positive_sets = [profile["relevant"]["holdout"].keys() for profile in profiles.values()]
    hard_sets = [profile["hard_negatives"]["holdout"].keys() for profile in profiles.values()]
    for case in cases:
        games = set(case["game_ids"])
        kind = case["kind"]
        _require(
            len(games) == len(case["game_ids"]) == 2 and games <= holdout
            and _text(case["shared"]) and _text(case["difference"]),
            f"{case['id']}: contrast must describe two distinct holdout games",
        )
        first, second = (set(by_id[game_id]["genres"]) for game_id in case["game_ids"])
        if kind == "same_genre_distinct_mechanics":
            _require(first == second, f"{case['id']}: expected matching genres")
        if kind == "cross_genre_shared_mechanic":
            _require(first.isdisjoint(second), f"{case['id']}: expected disjoint genres")
        if kind in SHARED_EXPERIENCE:
            _require(any(games <= labels for labels in positive_sets), f"{case['id']}: no common positive profile")
        else:
            _require(
                any(len(games & positive) == len(games & hard) == 1
                    for positive, hard in zip(positive_sets, hard_sets, strict=True)),
                f"{case['id']}: expected a positive and a hard negative for one profile",
            )


def _validate_scenarios(scenarios, by_id, holdout, profiles):
    _require(
        {row["kind"] for row in scenarios} == {"cold_start", "cross_genre", "session_shift"}
        and len({row["id"] for row in scenarios}) == len(scenarios),
        "missing scenario kind or duplicate scenario ID",
    )
    for scenario in scenarios:
        name = scenario["id"]
        _require(scenario["split"] == "holdout", f"{name}: expected the frozen holdout pool")
        kind = scenario["kind"]
        if kind == "cold_start":
            profile = profiles.get(scenario["profile_id"])
            _require(
                scenario["feedback_prefix"] == 0 and (
                    (scenario["profile_id"] is None and scenario["genres"] == [])
                    or (profile is not None and scenario["genres"] == profile["genres"])
                ),
                f"{name}: cold start must agree with the declared signal and have no feedback",
            )
        elif kind == "cross_genre":
            profile = profiles[scenario["profile_id"]]
            excluded = set(scenario["exclude_genres"])
            pool = {game_id for game_id in holdout if excluded.isdisjoint(by_id[game_id]["genres"])}
            _require(
                excluded == set(profile["reference_genres"])
                and scenario["feedback_prefix"] <= len(profile["feedback"])
                and len(pool & profile["relevant"]["holdout"].keys()) >= max(K, scenario["minimum_relevant"])
                and len(pool & profile["hard_negatives"]["holdout"].keys()) >= K,
                f"{name}: cross-genre pool lacks enough labeled positives or hard negatives",
            )
        else:
            phases = scenario["phases"]
            _require(
                [(row["phase"], row["scope"]) for row in phases]
                == [("before", "long_term"), ("during", "session"), ("after", "long_term")],
                f"{name}: expected before, during and after phases",
            )
            before, during, after = phases
            _require(
                before["profile_id"] == after["profile_id"] != during["profile_id"]
                and before["feedback_prefix"] == after["feedback_prefix"]
                and all(0 <= phase["feedback_prefix"] <= len(profiles[phase["profile_id"]]["feedback"])
                        for phase in phases),
                f"{name}: expected a separate session and restoration of the long-term profile",
            )
            previous = profiles[before["profile_id"]]["relevant"]["holdout"].keys()
            active = profiles[during["profile_id"]]["relevant"]["holdout"].keys()
            _require(
                min(len(previous - active), len(active - previous)) >= K,
                f"{name}: the two intentions have too few different positives",
            )


def validate_benchmark(directory: Path) -> tuple[dict, dict]:
    catalog_path = directory / "catalog.json"
    splits_path = directory / "splits.json"
    profiles = _read_json(directory / "profiles.json")
    split_doc = _read_json(splits_path)
    catalog = _read_json(catalog_path)
    _require(
        profiles["benchmark_id"] == split_doc["benchmark_id"]
        and profiles["synthetic"] is split_doc["synthetic"] is True,
        "inconsistent benchmark identity or source type",
    )
    catalog_hash = sha256(catalog_path.read_bytes()).hexdigest()
    _require(
        profiles["catalog_sha256"] == split_doc["catalog_sha256"] == catalog_hash
        and profiles["splits_sha256"] == sha256(splits_path.read_bytes()).hexdigest(),
        "catalog or split checksum does not match the frozen labeling snapshot",
    )
    _require(
        100 <= len(catalog) <= 150 and import_catalog(catalog_path).catalog == catalog
        and all(game["synthetic"] is True and
                all(urlsplit(game[field]).hostname.endswith(".invalid") for field in ("source_url", "launch_url"))
                for game in catalog),
        "expected 100–150 canonical, unique and explicitly synthetic v0 games",
    )
    _require(
        all(len({game[field].casefold() for game in catalog}) == len(catalog)
            for field in ("title", "description", "how_to_play")),
        "catalog contains an exact duplicate title, description or instruction",
    )
    by_id = {game["game_id"]: game for game in catalog}
    genre_counts = Counter(genre for game in catalog for genre in game["genres"])
    splits = split_doc["splits"]
    pools = {name: set(splits[name]) for name in SPLITS}
    _require(
        set(splits) == set(SPLITS) and set.union(*pools.values()) == by_id.keys()
        and sum(map(len, pools.values())) == len(by_id)
        and all(len(pools[name]) >= K and splits[name] == [key for key in by_id if key in pools[name]]
                for name in SPLITS),
        "splits must partition the catalog without duplicates and preserve candidate order",
    )
    indexed_profiles, coverage = _validate_profiles(profiles["profiles"], pools, genre_counts.keys())
    _validate_contrasts(split_doc["contrast_cases"], by_id, pools["holdout"], indexed_profiles)
    _validate_scenarios(split_doc["scenarios"], by_id, pools["holdout"], indexed_profiles)
    summary = {
        "games": len(catalog),
        "genres": dict(sorted(genre_counts.items())),
        "splits": {name: len(pools[name]) for name in SPLITS},
        "profiles": coverage,
        "contrasts": len(split_doc["contrast_cases"]),
        "scenarios": len(split_doc["scenarios"]),
    }
    return {**profiles, "splits": splits}, summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", type=Path, default=BENCHMARK)
    parser.add_argument("--ml-protocol", type=Path, help="Write the combined JSON accepted by work/ml")
    args = parser.parse_args()
    try:
        protocol, summary = validate_benchmark(args.benchmark)
        if args.ml_protocol:
            inputs = {(args.benchmark / name).resolve() for name in ("catalog.json", "profiles.json", "splits.json")}
            _require(args.ml_protocol.resolve() not in inputs, "use a separate path for the ML protocol")
            args.ml_protocol.parent.mkdir(parents=True, exist_ok=True)
            args.ml_protocol.write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Extended benchmark validation failed: {error}\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
