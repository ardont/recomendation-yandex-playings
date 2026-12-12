"""Import an approved local delivery through the catalog v0 importer."""

import json
from dataclasses import replace
from pathlib import Path

from .catalog import CatalogError, ImportResult, _collected_at, _read_rows, _text, _url, import_catalog


def _local_file(parent: Path, value, field: str) -> Path:
    filename = _text(value, field)
    if "://" in filename:
        raise CatalogError(f"{field}: expected a local JSON or CSV file")
    return parent / filename


def _source_details(value) -> dict:
    if not isinstance(value, dict):
        raise CatalogError("source: expected an object")
    kind = _text(value.get("kind"), "source.kind")
    if kind not in {"authorized", "synthetic"}:
        raise CatalogError("source.kind: expected authorized or synthetic")
    source = {
        "kind": kind,
        "source_url": _url(value.get("source_url"), "source.source_url"),
        "collected_at": _collected_at(value.get("collected_at")),
    }
    if kind == "authorized":
        source["permission_ref"] = _text(value.get("permission_ref"), "source.permission_ref")
    return source


def _tag_dictionary(path: Path) -> tuple[dict, int]:
    rows = _read_rows(path)
    tags = {}
    for index, row in enumerate(rows, 1):
        try:
            if not isinstance(row, dict):
                raise CatalogError("expected an object")
            tag_id = row.get("tag_id")
            if type(tag_id) is int:
                tag_id = str(tag_id)
            tag_id = _text(tag_id, "tag_id")
            tag = {
                "tag_id": tag_id,
                "title": _text(row.get("title"), "title"),
                "source_url": _url(row.get("source_url"), "source_url"),
            }
            if tags.setdefault(tag_id, tag) != tag:
                raise CatalogError(f"conflicting dictionary entries for tag_id {tag_id!r}")
        except CatalogError as error:
            raise CatalogError(f"{path}, record {index}: {error}") from error
    return tags, len(rows) - len(tags)


def import_source_package(path: Path) -> ImportResult:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise CatalogError(f"{path}: {error}") from error
    if not isinstance(manifest, dict):
        raise CatalogError(f"{path}: expected a package object")

    source = _source_details(manifest.get("source"))
    inputs = {"catalog": _local_file(path.parent, manifest.get("catalog"), "catalog")}
    for field in ("memberships", "source_tags"):
        if manifest.get(field) is not None:
            inputs[field] = _local_file(path.parent, manifest[field], field)

    result = import_catalog(inputs["catalog"], inputs.get("memberships"))
    synthetic = source["kind"] == "synthetic"
    if any(game["synthetic"] != synthetic for game in result.catalog):
        raise CatalogError(f"{path}: game synthetic flags must match source.kind")

    tags_path = inputs.get("source_tags")
    tags, duplicates = _tag_dictionary(tags_path) if tags_path is not None else ({}, 0)
    referenced_ids = {tag_id for game in result.catalog for tag_id in game["source_tags"]}
    unresolved_ids = referenced_ids - tags.keys()
    report = {
        **result.report,
        "source": source,
        "input_files": {name: input_path.name for name, input_path in inputs.items()},
        "tag_dictionary": {
            "provided": tags_path is not None,
            "entries": len(tags),
            "duplicate_rows": duplicates,
            "referenced_ids": len(referenced_ids),
            "resolved_ids": len(referenced_ids) - len(unresolved_ids),
            "unresolved_ids": sorted(unresolved_ids),
            "games_with_unresolved_tags": sum(
                not unresolved_ids.isdisjoint(game["source_tags"]) for game in result.catalog
            ),
        },
    }
    return replace(result, report=report, source_tags=list(tags.values()))
