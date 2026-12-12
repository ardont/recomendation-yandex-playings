"""Check frozen benchmark snapshots, text overlap and final taxonomy evidence."""

import argparse
import json
import re
import subprocess
import unicodedata
from collections import Counter
from hashlib import sha256
from itertools import combinations, product
from pathlib import Path
from urllib.parse import urlsplit

from scripts.validate_extended_benchmark import BENCHMARK, validate_benchmark


ROOT = BENCHMARK.parents[2]
FINAL = ROOT / "data/benchmarks/taxonomy-final/holdout.json"
REPORT = BENCHMARK / "stage5_audit.json"
STAGE4 = "dc66ede0d7cefe0c18fd9621ea4e8faed9367cbb"
FINAL_FREEZE = "d35e528b8ccaef6387e3fb10788ac034cd375241"
ML = "ddd35190a1a74ccf4cccde4410441a4896ed6fd9"
ACTIVE_RUN = "data/experiments/stage4/extended/exploration_results.json"
PREVIOUS = {
    "stage3_catalog": ("6ddb67bf44463424af8bfd1c4995d7fc021e53c3", "data/fixtures/dev_catalog.json"),
    "product_development": ("f2b60ab90efd99e3d970a7537f5d8b0a2f4e5540", "data/fixtures/product_catalog.json"),
    "taxonomy_stage3_holdout": (ML, "data/fixtures/taxonomy_stage3_holdout.json"),
}
TEXT_FIELDS = ("description", "how_to_play")
MIN_SHARED_GRAMS = 4
MIN_SHORTER_COVERAGE = 0.30


def _git_bytes(commit, path):
    return subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=ROOT)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _frozen(path, commit):
    data = path.read_bytes()
    relpath = path.relative_to(ROOT).as_posix()
    _require(data == _git_bytes(commit, relpath), f"{relpath}: differs from {commit}")
    return data


def _tokens(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return tuple(re.findall(r"[^\W_]+", text))


def _spans(games):
    for game in games:
        for field in TEXT_FIELDS:
            if tokens := _tokens(game.get(field) or ""):
                grams = set(zip(tokens, tokens[1:], tokens[2:], tokens[3:]))
                yield game["game_id"], field, tokens, grams


def _text_matches(pairs):
    matches = []
    for left, right in pairs:
        left_id, left_field, left_tokens, left_grams = left
        right_id, right_field, right_tokens, right_grams = right
        if left_id == right_id:
            continue
        overlap = len(left_grams & right_grams)
        shorter = min(len(left_grams), len(right_grams))
        fraction = overlap / shorter if shorter else 0
        exact = left_tokens == right_tokens
        if exact or (overlap >= MIN_SHARED_GRAMS and fraction >= MIN_SHORTER_COVERAGE):
            matches.append({
                "left": {"game_id": left_id, "field": left_field},
                "right": {"game_id": right_id, "field": right_field},
                "exact": exact,
                "shared_4grams": overlap,
                "shorter_coverage": round(fraction, 4),
            })
    return matches


def _load_reference(commit, path):
    blob = _git_bytes(commit, path)
    return json.loads(blob), {"commit": commit, "path": path, "sha256": sha256(blob).hexdigest()}


def _validate_novelty(games, prior, scope):
    previous_ids = {game["game_id"] for game in prior}
    previous_titles = {_tokens(game["title"]) for game in prior}
    _require(not previous_ids.intersection(game["game_id"] for game in games), f"{scope}: reused game ID")
    _require(not previous_titles.intersection(_tokens(game["title"]) for game in games), f"{scope}: reused title")
    _require(not _text_matches(product(_spans(games), _spans(prior))), f"{scope}: text overlaps a previous benchmark")
    return len(previous_ids)


def _validate_query_log(protocol, catalog_hash):
    run, snapshot = _load_reference(ML, ACTIVE_RUN)
    splits = protocol["splits"]
    query = set(splits["feedback"] + splits["development"])
    holdout = set(splits["holdout"])
    observed = run["protocol"]
    _require(
        run["provenance"]["sha256"]["catalog"] == catalog_hash
        and set(observed["query"]) == query and set(observed["holdout"]) == set(run["holdout"]) == holdout,
        "published run does not match the frozen catalog and split",
    )
    profiles = {profile["id"]: profile for profile in protocol["profiles"]}
    logged = {profile["id"]: profile for profile in observed["profiles"]}
    _require(profiles.keys() == logged.keys(), "published run uses different profiles")
    for profile_id, profile in profiles.items():
        oracle = logged[profile_id]
        feedback = profile["feedback"]
        allowed = {row["game_id"] for row in feedback} | set(splits["development"])
        liked = {row["game_id"] for row in feedback if row["reaction"] == "like"}
        liked.update(profile["relevant"]["development"])
        _require(
            set(oracle["query"]) == allowed and set(oracle["query_likes"]) == liked
            and set(oracle["fixed_feedback"]) <= allowed
            and oracle["holdout_relevance"] == dict.fromkeys(profile["relevant"]["holdout"], 1),
            f"{profile_id}: active-learning labels or candidate pools differ from the frozen protocol",
        )
    for row in run["active_steps"]:
        oracle = logged[row["profile"]]
        game_id = row["query_game"]
        _require(
            game_id in oracle["query"] and game_id not in holdout
            and row["reaction"] == ("like" if game_id in oracle["query_likes"] else "dislike"),
            "published active-learning run used an out-of-pool query or mismatched reaction",
        )
    for row in (*run["active_steps"], *run["fixed_results"]):
        _require(set(row["top_5"]) <= holdout, "published ranking left the holdout pool")
    return {
        **snapshot,
        "active_steps_checked": len(run["active_steps"]),
        "fixed_rankings_checked": len(run["fixed_results"]),
        "out_of_pool_queries": 0,
    }


def _validate_final(holdout, tags, earlier_reviewed):
    reviewed = holdout["reviewed_tags"]
    games = holdout["games"]
    _require(holdout["split"] == "test" and holdout["synthetic"] is True, "expected a test-only synthetic holdout")
    _require(reviewed == earlier_reviewed and set(reviewed) <= tags, "scope differs from the frozen classifier")
    ids = {game["game_id"] for game in games}
    _require(len(ids) == len(games), "duplicate final holdout IDs")
    positives = Counter()
    for game in games:
        game_id = game["game_id"]
        gold = set(game["gold"])
        _require(
            game["synthetic"] is True and game_id.startswith("tax-final-")
            and all(urlsplit(game[key]).hostname.endswith(".invalid") for key in ("source_url", "launch_url")),
            f"{game_id}: expected original synthetic metadata",
        )
        _require(
            gold == game["evidence"].keys() and gold <= set(reviewed)
            and len(gold) == len(game["gold"])
            and game["hard_negatives"].keys() <= set(reviewed) - gold,
            f"{game_id}: inconsistent reviewed labels",
        )
        for tag_id, row in game["evidence"].items():
            field, quote = row["field"], row["quote"]
            _require(field in TEXT_FIELDS and quote and quote in game[field], f"{game_id}/{tag_id}: missing evidence")
        positives.update(gold)
    _require(all(3 <= positives[tag_id] <= len(games) - 3 for tag_id in reviewed), "insufficient per-tag support")
    return positives


def run_audit():
    ext_files = {
        name: _frozen(BENCHMARK / name, STAGE4)
        for name in ("catalog.json", "profiles.json", "splits.json")
    }
    protocol, stage4_summary = validate_benchmark(BENCHMARK)
    split_doc = json.loads(ext_files["splits.json"])
    games = json.loads(ext_files["catalog.json"])
    by_id = {game["game_id"]: game for game in games}
    split_by_id = {key: split for split, keys in protocol["splits"].items() for key in keys}
    stage4_matches = _text_matches(combinations(_spans(games), 2))
    crosses = [
        match for match in stage4_matches
        if split_by_id[match["left"]["game_id"]] != split_by_id[match["right"]["game_id"]]
    ]
    allowed_pairs = {frozenset(case["game_ids"]) for case in split_doc["contrast_cases"]}
    _require(not crosses, "text overlap between Stage 4 splits")
    _require(
        all(frozenset((row["left"]["game_id"], row["right"]["game_id"])) in allowed_pairs
            for row in stage4_matches),
        "unexpected Stage 4 text overlap outside declared contrast pairs",
    )

    prior = []
    snapshots = {}
    for name, (commit, path) in PREVIOUS.items():
        document, metadata = _load_reference(commit, path)
        rows = document["games"] if isinstance(document, dict) else document
        prior.extend(rows)
        snapshots[name] = {**metadata, "games": len(rows)}
    checked_for_stage4 = _validate_novelty(games, prior, "Stage 4")
    prior.extend(games)
    frozen_stage3, taxonomy = PREVIOUS["taxonomy_stage3_holdout"], "data/fixtures/taxonomy_induction/taxonomy.json"
    old_labels, _ = _load_reference(*frozen_stage3)
    vocabulary, taxonomy_source = _load_reference(ML, taxonomy)
    final_blob = _frozen(FINAL, FINAL_FREEZE)
    final = json.loads(final_blob)
    final_games = final["games"]
    positives = _validate_final(final, {tag["id"] for tag in vocabulary["tags"]}, old_labels["reviewed_tags"])
    checked_for_final = _validate_novelty(final_games, prior, "final classification holdout")
    _require(not _text_matches(combinations(_spans(final_games), 2)), "near-duplicate final test cards")

    profiles = {profile["id"]: profile for profile in protocol["profiles"]}
    transitions = {}
    for case in split_doc["scenarios"]:
        if case["kind"] != "cross_genre":
            continue
        excluded = set(case["exclude_genres"])
        candidates = {game_id for game_id in protocol["splits"]["holdout"]
                      if excluded.isdisjoint(by_id[game_id]["genres"])}
        profile = profiles[case["profile_id"]]
        transitions[case["id"]] = {
            "eligible": len(candidates),
            "positive": len(candidates & profile["relevant"]["holdout"].keys()),
            "hard_negative": len(candidates & profile["hard_negatives"]["holdout"].keys()),
        }
    review_items = sum(len(p["feedback"]) for p in profiles.values()) + len(profiles) * (
        len(protocol["splits"]["development"]) + len(protocol["splits"]["holdout"])
    )
    return {
        "stage4": {
            "commit": STAGE4,
            "sha256": {name: sha256(value).hexdigest() for name, value in ext_files.items()},
            "summary": stage4_summary,
            "blind_review_items": review_items,
            "cross_split_text_matches": crosses,
            "text_matches_within_splits": stage4_matches,
            "previous_unique_game_ids_checked": checked_for_stage4,
            "cross_genre_scenarios": transitions,
            "published_query_log": _validate_query_log(protocol, sha256(ext_files["catalog.json"]).hexdigest()),
        },
        "overlap_method": {
            "fields": list(TEXT_FIELDS),
            "normalization": "Unicode NFKC, casefold, ё→е, word tokenization",
            "minimum_shared_word_4grams": MIN_SHARED_GRAMS,
            "minimum_shorter_coverage": MIN_SHORTER_COVERAGE,
            "exact_normalized_text_also_checked": True,
        },
        "final": {
            "dataset_id": final["dataset_id"],
            "freeze_commit": FINAL_FREEZE,
            "sha256": sha256(final_blob).hexdigest(),
            "taxonomy": {**taxonomy_source, "version": vocabulary["version"]},
            "previous_snapshots": snapshots,
            "previous_unique_game_ids_checked": checked_for_final,
            "games": len(final_games),
            "reviewed_tags": len(final["reviewed_tags"]),
            "positive_by_tag": {tag_id: positives[tag_id] for tag_id in final["reviewed_tags"]},
            "positive_pairs": positives.total(),
            "negative_pairs": len(final_games) * len(final["reviewed_tags"]) - positives.total(),
            "documented_hard_negatives": sum(len(game["hard_negatives"]) for game in final_games),
            "model_scored_in_audit": False,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare with the committed machine-readable report")
    args = parser.parse_args()
    try:
        report = run_audit()
        if args.check:
            _require(report == json.loads(REPORT.read_text(encoding="utf-8")), "audit report differs from the snapshot")
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Benchmark audit failed: {error}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
