"""Fit taxonomy variants on development labels and audit locked test sets."""

import argparse
import csv
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.evaluate import digest
from scripts.evaluate_active_learning import verify_baseline
from src.recommender.io import read_json
from src.taxonomy.embeddings import MODEL_VERSION, MiniLMEncoder
from src.taxonomy.refinement import VARIANTS, calibrate, compare, score_variants


def select_catalog(catalog, labels, checked):
    rows = {game["game_id"]: game for game in catalog}
    if len(rows) != len(catalog) or not labels or not labels.keys() <= rows.keys():
        raise ValueError("Разметка не соответствует списку ID каталога")
    for game_id, truth in labels.items():
        if len(set(truth)) != len(truth) or not set(truth) <= checked:
            raise ValueError(f"{game_id}: дубли или неизвестные метки")
    return [rows[game_id] for game_id in labels]


def assess(catalog, labels, prototypes, checked, encoder, settings, thresholds=None):
    rows = select_catalog(catalog, labels, checked)
    scores = score_variants(rows, prototypes, encoder, settings)
    if thresholds is None:
        thresholds = calibrate(scores, labels, checked, settings)
    results = {
        name: compare(scores[name], labels, checked, values["shared"], values["per_tag"])
        for name, values in thresholds.items()
    }
    return scores, thresholds, {
        "games": len(labels),
        "synthetic": all(game.get("synthetic") is True for game in rows),
        "text_coverage": {field: sum(bool(game.get(field)) for game in rows)
                          for field in ("description", "how_to_play")},
        "variants": results,
    }


def error_traces(results, scores, labels, selected):
    interesting = dict.fromkeys(
        pair for name in ("stage3", selected, "lexical_hybrid")
        for polarity in ("false_positives", "false_negatives")
        for pair in results[name][polarity]
    )
    variants = tuple(dict.fromkeys(("stage3", selected, "lexical_hybrid", "description", "instructions")))
    result = []
    for game_id, tag_id in interesting:
        evidence = {name: scores[name][game_id].get(tag_id) for name in variants}
        result.append({
            "game_id": game_id, "tag_id": tag_id, "gold": tag_id in labels[game_id],
            "evidence": {name: asdict(value) if value is not None else None for name, value in evidence.items()},
        })
    return result


def write(output, report):
    output.mkdir(parents=True, exist_ok=True)
    (output / "taxonomy_refinement.json").write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False, indent=1) + "\n", encoding="utf-8"
    )
    with (output / "taxonomy_refinement.csv").open("w", encoding="utf-8", newline="") as file:
        fields = ("dataset", "variant", "tag_id", "threshold", "positives", "negatives", "tp", "fp", "fn",
                  "precision", "recall", "f1")
        writer = csv.DictWriter(file, fields, lineterminator="\n")
        writer.writeheader()
        for name, dataset in report["datasets"].items():
            for variant, values in dataset["variants"].items():
                thresholds = report["thresholds"][variant]
                for tag_id, row in [("micro", values["micro"]), *values["per_tag"].items()]:
                    writer.writerow({
                        "dataset": name, "variant": variant, "tag_id": tag_id,
                        "threshold": thresholds["per_tag"].get(tag_id, thresholds["shared"]), **row,
                    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True, type=Path, help="снимок синтетического каталога work/data")
    parser.add_argument("--product-development", type=Path, help="дополнительный синтетический каталог work/product")
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    parser.add_argument("--output", type=Path, default=ROOT / "data/experiments/stage4")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()

    fixtures = ROOT / "data/fixtures"
    recipes = fixtures / "taxonomy_stage4_recipes.json"
    extra_labels = fixtures / "taxonomy_stage4_development.json"
    source = fixtures / "taxonomy_induction/taxonomy.json"
    verify_baseline(read_json(fixtures / "active_learning_protocol.json"))
    if digest(args.catalog) != read_json(fixtures / "recommendation_profiles.json")["catalog_sha256"]:
        parser.error("Для исходного test нужен исходный снимок каталога")

    legacy = read_json(fixtures / "taxonomy_induction_labels.json")
    fresh = read_json(fixtures / "taxonomy_stage3_holdout.json")
    catalog = read_json(args.catalog)
    development_catalog, development = catalog, dict(legacy["dev"])
    if args.product_development:
        extra = read_json(extra_labels)
        if digest(args.product_development) != extra["catalog_sha256"]:
            parser.error("Снимок дополнительной development-выборки отличается от разметки")
        development_catalog = catalog + read_json(args.product_development)
        if set(development) & extra["development"].keys():
            parser.error("Development повторяет ID")
        development.update(extra["development"])
    old_test = legacy["test"]
    locked_holdout = {game["game_id"]: game["gold"] for game in fresh["games"]}
    if set(development) & (old_test.keys() | locked_holdout.keys()) or old_test.keys() & locked_holdout.keys():
        parser.error("Development и проверочные разметки должны быть непересекающимися")
    if set(legacy["reviewed_tags"]) != set(fresh["reviewed_tags"]):
        parser.error("В выборках должны проверяться одни и те же характеристики")

    checked = set(legacy["reviewed_tags"])
    prototypes = [tag for tag in read_json(source)["tags"] if tag["id"] in checked]
    if {tag["id"] for tag in prototypes} != checked:
        parser.error("Проверяемые характеристики отсутствуют в словаре")
    settings = read_json(recipes)
    encoder = MiniLMEncoder(args.cache, offline=args.offline)
    _, thresholds, dev_result = assess(development_catalog, development, prototypes, checked, encoder, settings)
    selected = max(VARIANTS, key=lambda name: dev_result["variants"][name]["micro"]["f1"])
    datasets = {"development": dev_result}
    for name, games, gold in (("legacy_test", catalog, old_test), ("locked_stage3_holdout", fresh["games"], locked_holdout)):
        scores, _, result = assess(games, gold, prototypes, checked, encoder, settings, thresholds)
        result["error_traces"] = error_traces(result["variants"], scores, gold, selected)
        datasets[name] = result
    report = {
        "model_version": MODEL_VERSION,
        "selected_on_development": selected,
        "thresholds": thresholds,
        "per_tag_minimum": {"positives": settings["min_dev_positives"], "negatives": settings["min_dev_negatives"]},
        "development_ids": list(development),
        "provenance": {
            name: digest(path) for name, path in {
                "catalog": args.catalog, "product_development": args.product_development,
                "taxonomy": source, "recipes": recipes,
                "product_development_labels": extra_labels if args.product_development else None,
            }.items() if path is not None
        },
        "datasets": datasets,
    }
    write(args.output, report)
    print(f"На development выбран {selected}")
    for name, dataset in datasets.items():
        print(name, "·", " ".join(f"{variant}={row['micro']['f1']:.3f}" for variant, row in dataset["variants"].items()))


if __name__ == "__main__":
    main()
