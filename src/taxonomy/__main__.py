"""Run with python -m src.taxonomy."""

import argparse
import csv
import hashlib
import json
import os
import tempfile
from pathlib import Path

import numpy as np
from filelock import FileLock

from .embeddings import MODEL_VERSION, MiniLMEncoder
from .induction import apply_review, cluster_terms, cosine_matrix, validate_catalog, validate_seed
from .report import render_report
from .scoring import choose_threshold, feature_rows, score_catalog, validate_labels
from .terms import extract_terms


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_artifacts(output, taxonomy, induction, embeddings, similarities, features,
                    matches, labels, selection):
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        staging = Path(folder)
        write_json(staging / "taxonomy.json", taxonomy)
        write_json(staging / "clusters.json", induction)
        np.save(staging / "term_embeddings.npy", embeddings, allow_pickle=False)
        order = [row["term"] for row in induction["terms"]]
        with (staging / "tag_similarity.csv").open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file, lineterminator="\n")
            writer.writerow(["term", *order])
            for term, row in zip(order, similarities, strict=True):
                writer.writerow([term, *(f"{value:.6f}" for value in row)])
        with (staging / "game_features.jsonl").open("w", encoding="utf-8") as file:
            for row in features:
                file.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        checksums = {
            file.name: hashlib.sha256(file.read_bytes()).hexdigest()
            for file in sorted(staging.iterdir())
        }
        (staging / "report.md").write_text(
            render_report(taxonomy, induction, features, matches, labels, selection, checksums),
            encoding="utf-8",
        )
        # Serialize concurrent writers. Publish checksums last as the completion marker.
        with FileLock(output.parent / f".{output.name}.taxonomy.lock", timeout=30):
            output.mkdir(exist_ok=True)
            filenames = [*checksums, "report.md"]
            for name in filenames:
                if (output / name).is_dir():
                    raise ValueError(f"Путь артефакта занят каталогом: {output / name}")
            for name in filenames:
                os.replace(staging / name, output / name)


def run(args):
    catalog_bytes = args.catalog.read_bytes()
    catalog = json.loads(catalog_bytes.decode("utf-8-sig"))
    seed = read_json(args.taxonomy)
    review = read_json(args.review) if args.review else {}
    labels = read_json(args.labels) if args.labels else None
    validate_catalog(catalog)
    validate_seed(seed)
    if args.labels:
        validate_labels(labels, catalog, seed["tags"])

    terms = extract_terms(catalog, seed.get("term_aliases", {}))
    encoder = MiniLMEncoder(args.cache, offline=args.offline)
    vectors = encoder.encode([row["embedding_text"] for row in terms])
    similarities = cosine_matrix(vectors)
    definitions = encoder.encode([f"{tag['label']}. {tag['definition']}" for tag in seed["tags"]])
    affinities = np.clip(vectors @ definitions.T, -1.0, 1.0)
    clusters = cluster_terms(terms, similarities, affinities, seed["tags"], args.distance)
    taxonomy = apply_review(seed, clusters, review)

    matches = score_catalog(catalog, taxonomy["tags"], encoder)
    threshold = choose_threshold(labels, matches, args.threshold)
    features = list(feature_rows(catalog, taxonomy, matches, threshold, MODEL_VERSION))
    induction = {
        "model_version": MODEL_VERSION,
        "taxonomy_version": taxonomy["version"],
        "dataset": {
            "catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
            "games": len(catalog),
            "synthetic": sum(game.get("synthetic") is True for game in catalog),
            "declared_non_synthetic": sum(game.get("synthetic") is False for game in catalog),
            "unspecified": sum("synthetic" not in game for game in catalog),
        },
        "linkage": "average",
        "distance": "1 - cosine",
        "distance_threshold": args.distance,
        "terms": terms,
        "clusters": clusters,
    }
    selection = (threshold, labels is not None and args.threshold is None)
    write_artifacts(args.output, taxonomy, induction, vectors, similarities, features, matches, labels, selection)
    print(f"{len(catalog)} игр, {len(terms)} терминов, {len(clusters)} кластеров, порог {threshold:.2f}")
    print(args.output.resolve())


def main():
    parser = argparse.ArgumentParser(description="Полуавтоматическая таксономия игровых характеристик")
    parser.add_argument("--catalog", required=True, type=Path, help="каталог в формате JSON v0")
    parser.add_argument("--taxonomy", type=Path, default=Path(__file__).with_name("seed.json"))
    parser.add_argument("--review", type=Path, help="JSON с ручными решениями по кластерам и родителям")
    parser.add_argument("--labels", type=Path, help="JSON с ручной разметкой dev и test")
    parser.add_argument("--output", type=Path, default=Path("data/processed"))
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    parser.add_argument("--offline", action="store_true", help="читать модель из локального кеша")
    parser.add_argument("--distance", type=float, default=0.22, help="порог расстояния average-linkage")
    parser.add_argument("--threshold", type=float, help="фиксированный порог cosine scoring")
    args = parser.parse_args()
    if not 0 < args.distance <= 2:
        parser.error("--distance должен быть в диапазоне (0, 2]")
    if args.threshold is not None and not -1 <= args.threshold <= 1:
        parser.error("--threshold должен быть в диапазоне [-1, 1]")
    try:
        run(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
