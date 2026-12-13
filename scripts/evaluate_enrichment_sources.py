"""Compare aspect classifiers on frozen, family-separated labels with four source sets."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import mean

from src.enrichment.__main__ import TAXONOMY
from src.enrichment.evidence import ASPECT_METHODS, source_mentions, summarize_aspects
from src.enrichment.phrases import AspectPhrases
from src.enrichment.pipeline import _incoming
from src.enrichment.sources import evidence_sources, review_updates
from src.ingestion.export import _write_json
from src.recommender.io import read_json
from src.taxonomy.embeddings import MODEL_VERSION, MiniLMEncoder
from src.taxonomy.induction import json_hash, validate_seed
from src.taxonomy.scoring import DEFAULT_THRESHOLD, encode_prototypes


SOURCE_SETS = {
    "description": ("description",),
    "with_instructions": ("description", "how_to_play"),
    "with_tags": ("description", "how_to_play", "source_tags"),
    "with_reviews": ("description", "how_to_play", "source_tags", "reviews"),
}
SPLITS = ("development", "holdout")
LABEL_KINDS = {"independent_human", "weak_ai", "synthetic_fixture"}


def load_labels(path, expected_hash, catalog, taxonomy):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected_hash.lower():
        raise ValueError("Labels differ from the frozen SHA-256")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("taxonomy_version") != taxonomy["version"]:
        raise ValueError("Labels must declare the baseline taxonomy_version")
    provenance = data.get("provenance")
    if (
        not isinstance(data.get("version"), str) or not data["version"].strip()
        or not isinstance(provenance, dict) or provenance.get("kind") not in LABEL_KINDS
        or not isinstance(provenance.get("source_ref"), str) or not provenance["source_ref"].strip()
    ):
        raise ValueError("Labels require a version, provenance kind and source_ref")
    tags = {row["id"] for row in taxonomy["tags"]}
    games, families = {}, {}
    rows = data.get("games")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Labels require a nonempty games array")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each game label must be an object")
        game_id, family, split = (row.get(key) for key in ("game_id", "family_id", "split"))
        if not isinstance(game_id, str) or game_id not in catalog or game_id in games:
            raise ValueError(f"Unknown or duplicate labeled game: {game_id!r}")
        if split not in SPLITS or not isinstance(family, str) or not family.strip():
            raise ValueError(f"{game_id}: a family_id and split are required")
        if families.setdefault(family.strip(), split) != split:
            raise ValueError(f"Game family crosses development and holdout: {family!r}")
        aspects = row.get("aspects")
        if (
            not isinstance(aspects, dict) or aspects.keys() - tags
            or any(bit is not None and type(bit) is not bool for bit in aspects.values())
            or not any(type(bit) is bool for bit in aspects.values())
        ):
            raise ValueError(f"{game_id}: review at least one known aspect with a boolean label")
        games[game_id] = row
    if set(families.values()) != set(SPLITS):
        raise ValueError("Freeze both development and holdout before evaluating")
    return data["version"], provenance["kind"], games


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _metrics(counts):
    tp, fp, fn, tn = (counts[key] for key in ("tp", "fp", "fn", "tn"))
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn, "positives": tp + fn,
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "f1": _ratio(2 * tp, 2 * tp + fp + fn),
    }


def _evaluate_variant(taxonomy, encoder, catalog, tags, reviews, labels, splits, *, method):
    prototypes = encode_prototypes(taxonomy["tags"], encoder)
    phrases = AspectPhrases(taxonomy["tags"]) if method == "grounded" else None
    reports = {}
    for split in splits:
        samples = [label for label in labels.values() if label["split"] == split]
        counts = {name: {} for name in SOURCE_SETS}
        errors = {name: [] for name in SOURCE_SETS}
        covered, available = Counter(), Counter()
        for label in samples:
            game_id = label["game_id"]
            game = catalog[game_id]
            sources = evidence_sources(
                game, [tags[key] for key in game["source_tags"] if key in tags], reviews.get(game_id, []),
            )
            sources = {key: value for key, value in sources.items() if value["kind"] != "title"}
            available.update({source["kind"] for source in sources.values()})
            all_mentions, _ = source_mentions(
                sources, taxonomy["tags"], encoder, prototypes=prototypes, phrases=phrases,
            )
            for name, kinds in SOURCE_SETS.items():
                mentions = {
                    tag_id: [row for row in values if row["kind"] in kinds]
                    for tag_id, values in all_mentions.items()
                }
                features, _ = summarize_aspects(game, taxonomy, MODEL_VERSION, mentions, grounded=phrases is not None)
                predicted = features["scores"]
                covered[name] += bool(predicted)
                for tag_id, expected in label["aspects"].items():
                    if expected is None:
                        continue
                    found = tag_id in predicted
                    outcome = ("tp" if expected else "fp") if found else ("fn" if expected else "tn")
                    counts[name].setdefault(tag_id, Counter())[outcome] += 1
                    if found != expected:
                        errors[name].append({
                            "game_id": game_id, "tag_id": tag_id, "kind": outcome,
                            "score": predicted.get(tag_id),
                            "supporting_sources": sorted({
                                row["kind"] for row in mentions.get(tag_id, []) if row["polarity"] == "supports"
                            }),
                            "denying_sources": sorted({
                                row["kind"] for row in mentions.get(tag_id, []) if row["polarity"] == "denies"
                            }),
                        })
        results = {}
        for name, groups in counts.items():
            total = Counter()
            for value in groups.values():
                total.update(value)
            per_tag = {key: _metrics(groups[key]) for key in sorted(groups)}
            macro = [tag["f1"] for tag in per_tag.values() if tag["f1"] is not None]
            results[name] = {
                "games_with_aspects": covered[name], "judged_pairs": sum(total.values()),
                "micro": _metrics(total), "macro_f1": mean(macro) if macro else None,
                "macro_f1_tags": len(macro), "per_tag": per_tag, "errors": errors[name],
            }
        reports[split] = {
            "games": len(samples), "families": len({row["family_id"] for row in samples}),
            "games_with_sources": {kind: available[kind] for kind in SOURCE_SETS["with_reviews"]},
            "source_sets": results,
        }
    return reports


def evaluate(package, taxonomy_path, labels_path, labels_sha256, encoder_factory, *,
             reviews_path=None, candidate_taxonomy=None, split="development"):
    imported = _incoming(package)
    catalog = {row["game_id"]: row for row in imported.catalog}
    tags = {row["tag_id"]: row for row in imported.source_tags}
    taxonomy = read_json(taxonomy_path)
    validate_seed(taxonomy)
    label_version, label_kind, labels = load_labels(labels_path, labels_sha256, catalog, taxonomy)
    reviews, duplicates, ignored = review_updates(reviews_path, catalog, {})
    variants = {"minilm": (taxonomy, "minilm"), "grounded": (taxonomy, "grounded")}
    if candidate_taxonomy:
        candidate = read_json(candidate_taxonomy)
        validate_seed(candidate)
        baseline_ids = [(tag["id"], tag["group"]) for tag in taxonomy["tags"]]
        candidate_ids = [(tag["id"], tag["group"]) for tag in candidate["tags"]]
        if sorted(baseline_ids) != sorted(candidate_ids) or candidate["version"] == taxonomy["version"]:
            raise ValueError("Candidate taxonomy requires the same aspect IDs/facets and a new version")
        variants["minilm_expanded_definitions"] = (candidate, "minilm")
        variants["grounded_expanded_taxonomy"] = (candidate, "grounded")

    encoder = encoder_factory()
    results = {}
    for name, (dictionary, method) in variants.items():
        results[name] = {
            "algorithm_version": ASPECT_METHODS[method],
            "taxonomy_version": dictionary["version"], "taxonomy_sha256": json_hash(dictionary),
            "splits": _evaluate_variant(
                dictionary, encoder, catalog, tags, reviews, labels,
                SPLITS if split == "both" else (split,), method=method,
            ),
        }
    return {
        "source_kind": imported.report["source"]["kind"],
        "catalog_sha256": json_hash(imported.catalog), "source_tags_sha256": json_hash(imported.source_tags),
        "reviews_sha256": json_hash(reviews), "duplicate_reviews": duplicates, "ignored_reviews": ignored,
        "label_kind": label_kind, "label_version": label_version, "labels_sha256": labels_sha256.lower(),
        "model_version": MODEL_VERSION, "minilm_threshold": DEFAULT_THRESHOLD,
        "sources": SOURCE_SETS, "variants": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--taxonomy", type=Path, default=TAXONOMY)
    parser.add_argument("--candidate-taxonomy", type=Path)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--labels-sha256", required=True)
    parser.add_argument("--split", choices=(*SPLITS, "both"), default="development")
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = evaluate(
        args.package, args.taxonomy, args.labels, args.labels_sha256,
        lambda: MiniLMEncoder(args.cache, offline=True), reviews_path=args.reviews,
        candidate_taxonomy=args.candidate_taxonomy, split=args.split,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(args.output, report)
    print(f"{report['label_kind']} · {args.output}")


if __name__ == "__main__":
    main()
