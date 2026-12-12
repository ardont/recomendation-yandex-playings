"""Prepare offline semantic vectors alongside existing v0 taxonomy features."""

import argparse
from pathlib import Path

import numpy as np

from src.taxonomy.embeddings import MODEL_VERSION, MiniLMEncoder
from src.taxonomy.induction import validate_catalog

from .io import read_json, read_jsonl, read_source_tags, write_jsonl


def game_embeddings(catalog, encoder):
    """Mean-pool normalized sentence vectors within each field and weight fields equally."""
    texts = {}
    for game in catalog:
        texts[game["game_id"]] = [
            chunks for field in ("description", "how_to_play")
            if (chunks := list(encoder.chunks(game.get(field) or "")))
        ]
    unique = list(dict.fromkeys(
        value for fields in texts.values() for chunks in fields for value in chunks
    ))
    vectors = dict(zip(unique, encoder.encode(unique), strict=True))
    result = {}
    for game_id, fields in texts.items():
        if not fields:
            continue
        vector = np.mean([np.mean([vectors[text] for text in chunks], axis=0) for chunks in fields], axis=0)
        norm = np.linalg.norm(vector)
        if norm > 1e-12:
            result[game_id] = np.round(vector / norm, 7).tolist()
    return result


def prepare(catalog, taxonomy_features, encoder, source_tags=None, taxonomy=None):
    validate_catalog(catalog)
    by_id = {}
    for row in taxonomy_features:
        game_id = row["game_id"]
        if game_id in by_id:
            raise ValueError(f"Повторяющийся game_id в признаках: {game_id}")
        by_id[game_id] = row
    vocabulary = {tag["id"]: tag["label"] for tag in taxonomy["tags"]} if taxonomy else {}
    embeddings = game_embeddings(catalog, encoder)
    for game in catalog:
        game_id = game["game_id"]
        row = by_id.get(game_id, {})
        if taxonomy and row and row.get("taxonomy_version") != taxonomy["version"]:
            raise ValueError(f"{game_id}: версия разметки отличается от версии словаря таксономии")
        result = {
            **row,
            "game_id": game_id,
            "synthetic": game.get("synthetic"),
            "scores": row.get("scores", {}),
            "semantic_model_version": MODEL_VERSION,
            "semantic_embedding": embeddings.get(game_id),
        }
        if vocabulary:
            result["tag_titles"] = {key: vocabulary[key] for key in result["scores"] if key in vocabulary}
        if source_tags is not None:
            raw_tags = list(dict.fromkeys(game.get("source_tags") or ()))
            result["source_tag_titles"] = {key: source_tags[key] for key in raw_tags if key in source_tags}
            result["unknown_source_tag_ids"] = [key for key in raw_tags if key not in source_tags]
        yield result


def main():
    parser = argparse.ArgumentParser(description="Подготовить семантические признаки для ранжирования")
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--taxonomy-features", type=Path, help="существующий game_features.jsonl")
    parser.add_argument("--taxonomy", type=Path, help="taxonomy.json с названиями характеристик")
    parser.add_argument("--source-tags", type=Path, help="словарь Data Engineering, JSON или CSV")
    parser.add_argument("--cache", type=Path, default=Path(".cache/taxonomy/embeddings.sqlite"))
    parser.add_argument("--output", type=Path, default=Path("data/processed/game_features.jsonl"))
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()

    catalog = read_json(args.catalog)
    features = read_jsonl(args.taxonomy_features) if args.taxonomy_features else []
    taxonomy = read_json(args.taxonomy) if args.taxonomy else None
    source_tags = read_source_tags(args.source_tags) if args.source_tags else None
    encoder = MiniLMEncoder(args.cache, offline=args.offline)
    write_jsonl(args.output, prepare(catalog, features, encoder, source_tags, taxonomy))
    print(f"{len(catalog)} игр · {args.output}")


if __name__ == "__main__":
    main()
