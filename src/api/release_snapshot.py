"""Verify one authorized enrichment generation before serving its catalog."""

import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from string import hexdigits

from src.ingestion.catalog import CatalogError, ImportResult
from src.ingestion.dataset_stats import catalog_for_ml
from src.ingestion.source_package import _source_details
from src.ingestion.validation import MIN_REAL_GAMES, validate_real_catalog
from src.recommender.io import read_json, read_jsonl, read_source_tags
from src.taxonomy.induction import json_hash

from .artifacts import Artifacts, BUNDLED_ARTIFACTS, load_artifacts
from .carousel_ranking import load_evidence
from .catalog import Catalog

SNAPSHOT_FILES = (
    "catalog.json", "catalog_ml.json", "source_tags.json", "game_features.jsonl",
    "game_evidence.jsonl", "source_revisions.jsonl",
)


@dataclass(frozen=True)
class ReleaseSnapshot:
    path: Path
    snapshot_id: str
    manifest_sha256: str
    taxonomy: Path
    catalog: Catalog
    artifacts: Artifacts
    evidence: dict[str, dict]
    coverage: dict


def snapshot_taxonomy(path: Path) -> Path:
    taxonomy = path / "taxonomy.json"
    return taxonomy if taxonomy.is_file() else BUNDLED_ARTIFACTS / "taxonomy.json"


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def is_sha(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in hexdigits for char in value)


def verify_manifest(path, expected_sha):
    manifest_path = path / "manifest.json"
    digest = sha256(manifest_path)
    if expected_sha is not None and (not is_sha(expected_sha) or expected_sha.lower() != digest):
        raise CatalogError("SHA-256 манифеста не совпадает с указанным значением")
    manifest = read_json(manifest_path)
    if not isinstance(manifest, dict) or manifest.get("source_kind") != "authorized":
        raise CatalogError("Ожидается снимок с источником authorized")
    if not is_sha(manifest.get("snapshot_id")):
        raise CatalogError("В манифесте отсутствует корректный snapshot_id")
    hashes = manifest.get("sha256")
    if not isinstance(hashes, dict):
        raise CatalogError("В манифесте отсутствуют контрольные суммы файлов")
    for filename in SNAPSHOT_FILES:
        if hashes.get(filename) != sha256(path / filename):
            raise CatalogError(f"Контрольная сумма не совпадает для {filename}")
    return manifest, digest


def latest_revisions(path, game_ids):
    result = {}
    for revision in read_jsonl(path):
        game_id = revision.get("game_id")
        if game_id not in game_ids:
            raise CatalogError("Журнал ревизий содержит game_id вне каталога")
        result[game_id] = revision
    if result.keys() != game_ids:
        raise CatalogError("Журнал ревизий должен покрывать все игры каталога")
    return result


def validate_provenance(catalog, tags, revisions):
    groups = defaultdict(list)
    for game in catalog:
        if game.get("synthetic") is not False:
            raise CatalogError("Для каждой игры обязательна явная отметка synthetic=false")
        revision = revisions[game["game_id"]]
        inputs = revision.get("inputs") or {}
        source = _source_details(inputs.get("game_source"))
        if inputs.get("game_sha256") != json_hash(game):
            raise CatalogError(f"{game['game_id']}: ревизия ссылается на другую карточку")
        groups[tuple(source.items())].append(game)

    for source, games in groups.items():
        check = validate_real_catalog(
            ImportResult(games, [], [], {"source": dict(source)}, source_tags=tags),
            minimum_games=0,
        )
        if not check["valid"]:
            raise CatalogError(". ".join(check["errors"]))


def validate_features(path, catalog, artifacts, evidence, revisions, configuration):
    if catalog.games.keys() != evidence.keys():
        raise CatalogError("game_evidence.jsonl должен покрывать все игры каталога")
    feature_rows = read_jsonl(path / "game_features.jsonl")
    if catalog.games.keys() != {row.game_id for row in artifacts.rows}:
        raise CatalogError("game_features.jsonl должен покрывать все игры каталога")

    features = {row["game_id"]: row for row in feature_rows}
    taxonomy_tags = artifacts.tags
    for game_id, row in evidence.items():
        revision = revisions[game_id]
        if (row["taxonomy_version"] != configuration["taxonomy_version"]
                or not row["feature_version"]
                or row["feature_version"] != revision.get("feature_version")
                or revision.get("feature_sha256") != json_hash(features[game_id])
                or any(aspect["tag_id"] not in taxonomy_tags for aspect in row["aspects"])):
            raise CatalogError(f"{game_id}: признаки, таксономия и ревизия расходятся")

    dimensions = {len(row.semantic_embedding or ()) for row in artifacts.rows}
    if len(dimensions) != 1 or 0 in dimensions:
        raise CatalogError("Для принимаемого снимка нужны векторы одной размерности для всех игр")
    semantic_versions = {row.semantic_model_version for row in artifacts.rows}
    if semantic_versions != {configuration.get("model_version")}:
        raise CatalogError("Версия семантической модели отличается от манифеста")
    return dimensions.pop()


def load_release_snapshot(path: Path, taxonomy: Path | None = None, expected_sha: str | None = None) -> ReleaseSnapshot:
    path = path.resolve(strict=True)
    manifest, digest = verify_manifest(path, expected_sha)
    taxonomy = taxonomy or snapshot_taxonomy(path)
    configuration = manifest.get("configuration")
    taxonomy_data = read_json(taxonomy)
    if (not isinstance(configuration, dict)
            or configuration.get("taxonomy_sha256") != json_hash(taxonomy_data)
            or configuration.get("taxonomy_version") != taxonomy_data.get("version")):
        raise CatalogError("Таксономия отличается от версии, использованной для снимка")

    prepared = read_json(path / "catalog_ml.json")
    catalog = Catalog.from_rows(prepared)
    if len(catalog.games) < MIN_REAL_GAMES:
        raise CatalogError(f"Нужно минимум {MIN_REAL_GAMES} игр. В снимке {len(catalog.games)}")
    if manifest.get("games") != len(catalog.games):
        raise CatalogError("Число игр в манифесте не совпадает с каталогом")
    raw = read_json(path / "catalog.json")
    tags = read_json(path / "source_tags.json")
    titles = read_source_tags(path / "source_tags.json")
    if len(tags) != len(titles) or catalog_for_ml(raw, {tag["tag_id"]: tag for tag in tags}) != prepared:
        raise CatalogError("catalog_ml.json расходится с исходным каталогом или словарём тегов")
    revisions = latest_revisions(path / "source_revisions.jsonl", catalog.games.keys())
    validate_provenance(raw, tags, revisions)
    genres = Counter(genre for game in catalog.games.values() for genre in game.genres)
    if not {"puzzles", "race"} <= genres.keys():
        raise CatalogError("Для трёх профилей приёмки нужны головоломки и гонки")

    artifacts = load_artifacts(catalog, path / "game_features.jsonl", taxonomy)
    evidence = load_evidence(path / "game_evidence.jsonl", catalog)
    dimension = validate_features(path, catalog, artifacts, evidence, revisions, configuration)
    coverage = {
        "games": len(catalog.games), "genres": dict(sorted(genres.items())),
        "semantic_rows": len(artifacts.rows), "embedding_dimensions": dimension,
        "games_with_aspects": sum(bool(row["aspects"]) for row in evidence.values()),
        "games_with_source_tags": sum(bool(game.source_tags) for game in catalog.games.values()),
        "source_tag_dictionary": len(titles),
        "observed_source_tag_ids": len({tag_id for game in raw for tag_id in game["source_tags"] if tag_id in titles}),
        "games_with_instructions": sum(bool(game.how_to_play) for game in catalog.games.values()),
        "unique_launch_urls": len({game.launch_url for game in catalog.games.values()}),
    }
    return ReleaseSnapshot(path, manifest["snapshot_id"], digest, taxonomy, catalog, artifacts, evidence, coverage)
