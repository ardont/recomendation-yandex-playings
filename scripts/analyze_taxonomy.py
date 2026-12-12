"""Audit the original text-labeling score and compare fixed input variants."""

import argparse
import csv
import hashlib
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.recommender.io import read_json
from src.taxonomy.embeddings import MODEL_VERSION, MiniLMEncoder
from src.taxonomy.scoring import DEFINITION_WEIGHT, evaluate_split, score_catalog
from src.taxonomy.terms import TEXT_FIELDS


THRESHOLD = 0.50  # Fixed using the previous stage's dev labels.
MIN_SUPPORT = 2
VARIANTS = {
    "original": (TEXT_FIELDS, DEFINITION_WEIGHT, False),
    "definition_only": (TEXT_FIELDS, 1.0, False),
    "with_synonyms": (TEXT_FIELDS, DEFINITION_WEIGHT, True),
    "description_only": (("description",), DEFINITION_WEIGHT, False),
    "instructions_only": (("how_to_play",), DEFINITION_WEIGHT, False),
}


def metrics(result):
    return {key: result[key] for key in ("tp", "fp", "fn", "precision", "recall", "f1")}


def error_rows(result, matches):
    errors = []
    for key, kind in (("false_positives", "FP"), ("false_negatives", "FN")):
        for game_id, tag_id in result[key]:
            evidence = {name: rows[game_id].get(tag_id) for name, rows in matches.items()}
            errors.append({
                "kind": kind, "game_id": game_id, "tag_id": tag_id,
                "by_variant": {name: asdict(item) if item else None for name, item in evidence.items()},
            })
    return errors


def analyze(catalog, gold, tags, encoder):
    games = {game["game_id"]: game for game in catalog}
    if len(games) != len(catalog) or not gold or not set(gold) <= games.keys():
        raise ValueError("Несовместимые ID карточек и ручных меток")
    reviewed = {tag["id"] for tag in tags}
    if any(len(set(labels)) != len(labels) or not set(labels) <= reviewed for labels in gold.values()):
        raise ValueError("В разметке есть неизвестные или дублирующиеся характеристики")

    subset = [game for game in catalog if game["game_id"] in gold]
    matches = {}
    for name, (fields, definition_weight, include_synonyms) in VARIANTS.items():
        prototypes = [
            {**tag, "positive_examples": list(dict.fromkeys(tag["positive_examples"] + tag["synonyms"]))}
            for tag in tags
        ] if include_synonyms else tags
        matches[name] = score_catalog(
            subset, prototypes, encoder, text_fields=fields, definition_weight=definition_weight
        )

    variants = {}
    for name, rows in matches.items():
        result = evaluate_split(gold, reviewed, rows, THRESHOLD)
        by_tag = {}
        for tag_id in sorted(reviewed):
            support = sum(tag_id in labels for labels in gold.values())
            negatives = len(gold) - support
            if min(support, negatives) >= MIN_SUPPORT:
                estimates = metrics(evaluate_split(gold, {tag_id}, rows, THRESHOLD))
            else:
                estimates = dict.fromkeys(("tp", "fp", "fn", "precision", "recall", "f1"))
            by_tag[tag_id] = {"positive": support, "negative": negatives, **estimates}
        variants[name] = {
            "micro": {
                "positive": sum(map(len, gold.values())),
                "negative": len(gold) * len(reviewed) - sum(map(len, gold.values())),
                **metrics(result),
            },
            "per_tag": by_tag,
        }

    original = evaluate_split(gold, reviewed, matches["original"], THRESHOLD)
    return {
        "synthetic": all(game.get("synthetic") is True for game in subset),
        "games": len(gold),
        "reviewed_tag_count": len(reviewed),
        "text_coverage": {
            field: sum(bool(game.get(field)) for game in subset) for field in TEXT_FIELDS
        },
        "variants": variants,
        "original_errors": error_rows(original, matches),
    }


def write_results(output, results):
    output.mkdir(parents=True, exist_ok=True)
    text = json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False)
    (output / "taxonomy_diagnostics.json").write_text(text + "\n", encoding="utf-8")
    with (output / "taxonomy_metrics.csv").open("w", encoding="utf-8", newline="") as file:
        fields = ("dataset", "variant", "tag_id", "positive", "negative", "tp", "fp", "fn",
                  "precision", "recall", "f1")
        writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for dataset, details in results["datasets"].items():
            for name, variant in details["variants"].items():
                for tag_id, scores in [("micro", variant["micro"]), *variant["per_tag"].items()]:
                    writer.writerow({"dataset": dataset, "variant": name, "tag_id": tag_id, **scores})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--legacy-labels", type=Path, default=ROOT / "data/fixtures/taxonomy_induction_labels.json")
    parser.add_argument("--fresh", type=Path, default=ROOT / "data/fixtures/taxonomy_stage3_holdout.json")
    parser.add_argument("--taxonomy", type=Path, default=ROOT / "data/fixtures/taxonomy_induction/taxonomy.json")
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    parser.add_argument("--output", type=Path, default=ROOT / "data/experiments/stage3")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()

    taxonomy = read_json(args.taxonomy)
    legacy, fresh = read_json(args.legacy_labels), read_json(args.fresh)
    original_catalog = read_json(args.catalog)
    old_ids = {game["game_id"] for game in original_catalog}
    if any(game["game_id"] in old_ids or game.get("synthetic") is not True for game in fresh["games"]):
        parser.error("Независимая проверка требует новых синтетических карточек")
    if set(legacy["reviewed_tags"]) != set(fresh["reviewed_tags"]):
        parser.error("Списки проверяемых характеристик должны совпадать")
    reviewed = set(legacy["reviewed_tags"])
    tags = [tag for tag in taxonomy["tags"] if tag["id"] in reviewed]
    if {tag["id"] for tag in tags} != reviewed or not reviewed:
        parser.error("Словарь должен содержать все проверяемые характеристики")
    encoder = MiniLMEncoder(args.cache, offline=args.offline)
    datasets = {
        "legacy_test": analyze(original_catalog, legacy["test"], tags, encoder),
        "fresh_holdout": analyze(fresh["games"], {game["game_id"]: game["gold"] for game in fresh["games"]},
                                 tags, encoder),
    }
    results = {
        "threshold": THRESHOLD,
        "minimum_positive_and_negative_support": MIN_SUPPORT,
        "model_version": MODEL_VERSION,
        "taxonomy_version": taxonomy["version"],
        "variants": {
            name: {
                "fields": fields, "definition_weight": weight,
                "synonyms_as_positive_prototypes": synonyms,
            }
            for name, (fields, weight, synonyms) in VARIANTS.items()
        },
        "provenance": {
            key: hashlib.sha256(getattr(args, key).read_bytes()).hexdigest()
            for key in ("catalog", "legacy_labels", "fresh", "taxonomy")
        },
        "vocabulary": {
            tag["id"]: {key: tag[key] for key in ("label", "definition", "synonyms", "positive_examples", "exclusions")}
            for tag in tags
        },
        "datasets": datasets,
    }
    write_results(args.output, results)
    for dataset, details in datasets.items():
        variants = details["variants"]
        print(dataset + " · " + ", ".join(f"{name} F1={row['micro']['f1']:.3f}" for name, row in variants.items()))
    print(args.output.resolve())


if __name__ == "__main__":
    main()
