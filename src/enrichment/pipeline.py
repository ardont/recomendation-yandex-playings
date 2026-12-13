"""Publish content-addressed enrichment snapshots through one atomic pointer."""

import os
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock

from src.ingestion.catalog import CatalogError
from src.ingestion.dataset_stats import catalog_for_ml
from src.ingestion.export import _write_json
from src.ingestion.source_package import import_source_package
from src.ingestion.validation import MIN_REAL_GAMES, validate_real_catalog
from src.recommender.io import iter_jsonl, read_json, read_jsonl, write_jsonl
from src.recommender.prepare import prepare
from src.taxonomy.embeddings import MODEL_VERSION
from src.taxonomy.induction import json_hash, validate_seed
from src.taxonomy.scoring import encode_prototypes

from .evidence import ASPECT_METHODS, build_aspects
from .phrases import AspectPhrases
from .sources import evidence_sources, review_updates, session_properties, session_updates, updated_at


CHANGED_BATCH_SIZE = 64
FILES = (
    "catalog.json", "catalog_ml.json", "source_tags.json",
    "game_features.jsonl", "game_evidence.jsonl", "source_revisions.jsonl",
)


@dataclass(frozen=True)
class UpdateResult:
    snapshot: Path
    changed_game_ids: tuple[str, ...]
    duplicate_reviews: int
    ignored_reviews: int


def _checksum(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def _manifest(path):
    manifest = read_json(path / "manifest.json")
    if path.name != manifest["snapshot_id"] or any(
        _checksum(path / name) != manifest["sha256"].get(name) for name in FILES
    ):
        raise CatalogError(f"Enrichment snapshot checksum mismatch: {path}")
    return manifest


def _load(root, configuration):
    pointer = root / "current"
    if not pointer.is_symlink() and not pointer.exists():
        return None, None, {}, {}, {}, {}, {}
    path = pointer.resolve(strict=True)
    if not pointer.is_symlink() or path.parent != root / "snapshots":
        raise CatalogError("current must point to a snapshot in this output directory")
    manifest = _manifest(path)
    if manifest["configuration"] != configuration:
        raise CatalogError("Taxonomy, algorithm or model changed. Rebuild in a new output directory.")
    return (
        path, manifest["source_kind"],
        {row["game_id"]: row for row in read_json(path / "catalog.json")},
        {row["tag_id"]: row for row in read_json(path / "source_tags.json")},
        {row["game_id"]: row for row in read_jsonl(path / "game_features.jsonl")},
        {row["game_id"]: row for row in read_jsonl(path / "game_evidence.jsonl")},
        {
            row["game_id"]: {key: row[key] for key in ("inputs", "feature_version", "content_sha256")}
            for row in iter_jsonl(path / "source_revisions.jsonl")
        },
    )


def _incoming(path):
    result = import_source_package(path)
    if result.report["source"]["kind"] == "authorized":
        validation = validate_real_catalog(result, minimum_games=0)
        if not validation["valid"]:
            raise CatalogError("; ".join(validation["errors"]))
    elif result.report["duplicate_game_ids"]:
        raise CatalogError("Enrichment input contains duplicate game IDs")
    return result


def _build_rows(changes, tags, taxonomy, encoder, evidence, versions, prototypes, phrases):
    taxonomy_rows = []
    for game in changes:
        game_id = game["game_id"]
        revision = versions[game_id]
        inputs = revision["inputs"]
        sources = evidence_sources(game, inputs["tags"], inputs["reviews"])
        features, aspects, mentions, tones = build_aspects(
            game, taxonomy, encoder, MODEL_VERSION, sources, prototypes=prototypes, phrases=phrases,
        )
        taxonomy_rows.append(features)
        last = evidence.get(game_id)
        evidence[game_id] = {
            "game_id": game_id,
            "taxonomy_version": taxonomy["version"], "synthetic": game["synthetic"],
            "updated_at": updated_at(game, inputs["reviews"], inputs["session_annotation"], last and last["updated_at"]),
            "aspects": aspects, "session_properties": session_properties(inputs["session_annotation"]),
        }
        revision.update({"sources": sources, "aspect_mentions": mentions, "review_sentiment": tones})

    return prepare(
        changes, taxonomy_rows, encoder, {key: tag["title"] for key, tag in tags.items()}, taxonomy,
    )


def _publish(root, version, catalog, tags, features, evidence, previous_snapshot, revisions, manifest):
    snapshots = root / "snapshots"
    snapshots.mkdir(exist_ok=True)
    target = snapshots / version
    with TemporaryDirectory(prefix=".staging-", dir=snapshots) as temporary:
        staging = Path(temporary)
        _write_json(staging / "catalog.json", catalog)
        _write_json(staging / "catalog_ml.json", catalog_for_ml(catalog, tags))
        _write_json(staging / "source_tags.json", list(tags.values()))
        write_jsonl(staging / "game_features.jsonl", (features[game["game_id"]] for game in catalog))
        write_jsonl(staging / "game_evidence.jsonl", (evidence[game["game_id"]] for game in catalog))
        previous_history = previous_snapshot / "source_revisions.jsonl" if previous_snapshot is not None else None
        write_jsonl(staging / "source_revisions.jsonl", revisions, prefix_path=previous_history)
        manifest = {**manifest, "sha256": {name: _checksum(staging / name) for name in FILES}}
        _write_json(staging / "manifest.json", manifest)
        if target.exists():
            if _manifest(target) != manifest:
                raise CatalogError(f"Enrichment snapshot already exists with different contents: {target}")
        else:
            os.replace(staging, target)
    with TemporaryDirectory(prefix=".pointer-", dir=root) as temporary:
        link = Path(temporary) / "current"
        link.symlink_to(target.relative_to(root), target_is_directory=True)
        os.replace(link, root / "current")
    return target


def update_snapshot(
    root, *, taxonomy_path, encoder_factory, package=None, reviews_path=None, sessions_path=None,
    aspect_method="minilm",
):
    taxonomy = read_json(taxonomy_path)
    validate_seed(taxonomy)
    algorithm = ASPECT_METHODS[aspect_method]
    configuration = {
        "revision_format": 1, "algorithm_version": algorithm, "model_version": MODEL_VERSION,
        "taxonomy_version": taxonomy["version"], "taxonomy_sha256": json_hash(taxonomy),
    }
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with FileLock(str(root / ".update.lock"), timeout=30):
        current, kind, games, tags, features, evidence, previous = _load(root, configuration)
        before_tags = tags.copy()
        provenance = {game_id: row["inputs"]["game_source"] for game_id, row in previous.items()}
        if package is not None:
            result = _incoming(package)
            source = result.report["source"]
            if kind is not None and kind != source["kind"]:
                raise CatalogError("Keep the authorized catalog and synthetic demo in separate directories")
            kind = source["kind"]
            for game in result.catalog:
                game_id = game["game_id"]
                games[game_id], provenance[game_id] = game, source
            tags.update((row["tag_id"], row) for row in result.source_tags)
        if kind is None:
            raise CatalogError("Start a snapshot with --package")
        if kind == "authorized" and len(games) < MIN_REAL_GAMES:
            raise CatalogError(f"An authorized snapshot needs {MIN_REAL_GAMES} or more real games")

        reviews, duplicates, ignored = review_updates(reviews_path, games, previous)
        sessions = session_updates(sessions_path, games, previous)
        changes, versions = [], {}
        for game_id, game in games.items():
            inputs = {
                "game_sha256": json_hash(game), "game_source": provenance[game_id],
                "tags": [tags[tag_id] for tag_id in game["source_tags"] if tag_id in tags],
                "reviews": reviews.get(game_id, []), "session_annotation": sessions.get(game_id),
            }
            content_hash = json_hash(inputs)
            before = previous.get(game_id, {})
            if before.get("content_sha256") == content_hash:
                continue
            versions[game_id] = {
                "game_id": game_id,
                "previous_feature_version": before.get("feature_version"),
                "content_sha256": content_hash, "configuration": configuration, "inputs": inputs,
            }
            changes.append(game)
        if current is not None and not changes and tags == before_tags:
            return UpdateResult(current, (), duplicates, ignored)
        if changes:
            encoder = encoder_factory()
            prototypes = encode_prototypes(taxonomy["tags"], encoder)
            phrases = AspectPhrases(taxonomy["tags"]) if aspect_method == "grounded" else None
            for start in range(0, len(changes), CHANGED_BATCH_SIZE):
                batch = changes[start:start + CHANGED_BATCH_SIZE]
                rows = _build_rows(batch, tags, taxonomy, encoder, evidence, versions, prototypes, phrases)
                for row in rows:
                    game_id = row["game_id"]
                    features[game_id] = row
                    revision = versions[game_id]
                    revision["feature_sha256"] = json_hash(row)
                    digest = json_hash([revision, evidence[game_id]])
                    revision["feature_version"] = evidence[game_id]["feature_version"] = f"{algorithm}+{digest}"

        parent = current.name if current is not None else None
        snapshot_id = json_hash([
            configuration, kind, parent, [evidence[key]["feature_version"] for key in games], list(tags.values()),
        ])
        manifest = {
            "snapshot_id": snapshot_id, "parent_snapshot_id": parent, "configuration": configuration,
            "source_kind": kind, "changed_game_ids": list(versions), "games": len(games),
        }
        snapshot = _publish(
            root, snapshot_id, list(games.values()), tags, features, evidence, current, versions.values(), manifest,
        )
        return UpdateResult(snapshot, tuple(versions), duplicates, ignored)
