"""Normalize a local game catalog and resolve its supplied memberships."""

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


class CatalogError(ValueError):
    """Invalid catalog input."""


@dataclass
class ImportResult:
    catalog: list[dict]
    memberships: list[dict]
    matrix: list[dict]
    report: dict
    source_tags: list[dict] | None = None


def _read_rows(path: Path) -> list:
    with path.open(encoding="utf-8-sig", newline="") as source:
        if path.suffix.lower() == ".json":
            try:
                rows = json.load(source)
            except json.JSONDecodeError as error:
                raise CatalogError(f"{path}: {error}") from error
            if not isinstance(rows, list):
                raise CatalogError(f"{path}: expected a JSON array of records")
            return rows
        if path.suffix.lower() == ".csv":
            reader = csv.DictReader(source, strict=True)
            headers = reader.fieldnames
            if not headers or any(not header for header in headers) or len(headers) != len(set(headers)):
                raise CatalogError(f"{path}: expected a CSV header with unique field names")
            rows = []
            for row in reader:
                if None in row or None in row.values():
                    raise CatalogError(f"{path} line {reader.line_num}: wrong number of CSV fields")
                rows.append(row)
            return rows
    raise CatalogError(f"{path}: expected a .json or .csv file")


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{field}: expected non-empty text")
    return value.strip()


def _id(value) -> str:
    if type(value) is int:
        value = str(value)
    return _text(value, "game_id")


def _url(value, field: str) -> str:
    url = _text(value, field)
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme in {"http", "https"}
            and bool(parts.hostname)
            and parts.username is None
            and not any(char.isspace() or ord(char) < 32 for char in url)
        )
        _ = parts.port
    except ValueError:
        valid = False
    if not valid:
        raise CatalogError(f"{field}: expected an absolute HTTP(S) URL without credentials")
    return url


def _collected_at(value) -> str:
    value = _text(value, "collected_at")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    try:
        collected = datetime.fromisoformat(value)
        if collected.utcoffset() is not None:
            return collected.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError):
        pass
    raise CatalogError("collected_at: expected an ISO date or timestamp with a timezone")


def _array(value, field: str, *, from_csv: bool, optional: bool = False) -> list:
    if optional and (value is None or (from_csv and value == "")):
        return []
    if from_csv and isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as error:
            raise CatalogError(f"{field}: expected a JSON array in the CSV cell") from error
    if not isinstance(value, list):
        raise CatalogError(f"{field}: expected an array")
    return value


def _game(row, *, from_csv: bool) -> dict:
    if not isinstance(row, dict):
        raise CatalogError("expected an object")
    image_url = row.get("image_url")
    how_to_play = row.get("how_to_play")
    synthetic = row.get("synthetic", False)
    if from_csv and isinstance(synthetic, str):
        synthetic = {"": False, "false": False, "true": True}.get(synthetic.strip().lower())
    if type(synthetic) is not bool:
        raise CatalogError("synthetic: expected true or false")
    genres = _array(row.get("genres"), "genres", from_csv=from_csv)
    tags = _array(row.get("source_tags"), "source_tags", from_csv=from_csv, optional=True)

    return {
        "game_id": _id(row.get("game_id")),
        "title": _text(row.get("title"), "title"),
        "description": _text(row.get("description"), "description"),
        "genres": list(dict.fromkeys(_text(value, "genres") for value in genres)),
        "launch_url": _url(row.get("launch_url"), "launch_url"),
        "image_url": None if image_url in (None, "") else _url(image_url, "image_url"),
        "how_to_play": None if how_to_play in (None, "") else _text(how_to_play, "how_to_play"),
        "source_tags": list(dict.fromkeys(_text(value, "source_tags") for value in tags)),
        "source_url": _url(row.get("source_url"), "source_url"),
        "collected_at": _collected_at(row.get("collected_at")),
        "synthetic": synthetic,
    }


def _rank(value, *, from_csv: bool) -> int | None:
    if value is None or (from_csv and value == ""):
        return None
    if from_csv and isinstance(value, str):
        try:
            value = int(value)
        except ValueError as error:
            raise CatalogError("rank: expected a positive integer or null") from error
    if type(value) is not int or value < 1:
        raise CatalogError("rank: expected a positive integer or null")
    return value


def _membership(row, game_id: str | None, *, from_csv: bool) -> dict:
    if not isinstance(row, dict):
        raise CatalogError("membership: expected an object")
    referenced_id = _id(row.get("game_id")) if game_id is None or "game_id" in row else game_id
    if game_id is not None and game_id != referenced_id:
        raise CatalogError("membership: game_id differs from its parent game")

    genre = row.get("genre_id")
    region = row.get("region")
    return {
        "game_id": referenced_id,
        "genre_id": None if genre in (None, "") else _text(genre, "genre_id"),
        "category_id": _text(row.get("category_id"), "category_id"),
        "rank": _rank(row.get("rank"), from_csv=from_csv),
        "rank_basis": _text(row.get("rank_basis"), "rank_basis"),
        "source_url": _url(row.get("source_url"), "source_url"),
        "collected_at": _collected_at(row.get("collected_at")),
        "region": None if region in (None, "") else _text(region, "region"),
    }


def _merge_game(first: dict, other: dict) -> list[str]:
    if first["synthetic"] != other["synthetic"]:
        raise CatalogError("synthetic: conflicting values for one game_id")
    for field in ("genres", "source_tags"):
        first[field] = list(dict.fromkeys(first[field] + other[field]))

    conflicts = []
    for field in ("title", "description", "launch_url", "source_url", "collected_at", "image_url", "how_to_play"):
        if first[field] is None:
            first[field] = other[field]
        elif other[field] is not None and first[field] != other[field]:
            conflicts.append(field)
    return conflicts


def _resolve_memberships(evidence: list[tuple], games: dict) -> list[dict]:
    memberships = {}
    for item, origin in evidence:
        game = games.get(item["game_id"])
        if game is None:
            raise CatalogError(f"{origin}: membership refers to an unknown game_id")
        genre = item["genre_id"]
        if genre is not None and genre not in game["genres"]:
            raise CatalogError(f"{origin}: genre_id is absent from the game's genres")
        genres = [genre] if genre is not None else game["genres"] or [None]
        for confirmed_genre in genres:
            row = {**item, "genre_id": confirmed_genre}
            memberships[tuple(row.values())] = row
    return list(memberships.values())


def _matrix(games: dict, memberships: list[dict]) -> list[dict]:
    genres = dict.fromkeys(genre for game in games.values() for genre in game["genres"])
    categories = dict.fromkeys(row["category_id"] for row in memberships)
    games_order = {game_id: index for index, game_id in enumerate(games)}
    grouped = defaultdict(list)
    for member in memberships:
        grouped[member["genre_id"], member["category_id"]].append(member)

    result = []
    for genre in genres:
        for category in categories:
            observations = grouped.get((genre, category), ())
            game_ids = sorted({row["game_id"] for row in observations}, key=games_order.__getitem__)
            bases = {row["rank_basis"] for row in observations}
            sources = {row["source_url"] for row in observations}
            dates = {row["collected_at"] for row in observations}
            result.append({
                "genre_id": genre,
                "category_id": category,
                "status": "sample_confirmed" if game_ids else "unobserved",
                "candidate_count": None,
                "collected_count": len(game_ids),
                "rank_basis": "mixed" if len(bases) > 1 else next(iter(bases), None),
                "source_url": next(iter(sources)) if len(sources) == 1 else None,
                "collected_at": next(iter(dates)) if len(dates) == 1 else None,
                "game_ids": game_ids,
            })
    return result


def import_catalog(path: Path, memberships_path: Path | None = None) -> ImportResult:
    rows = _read_rows(path)
    from_csv = path.suffix.lower() == ".csv"
    games = {}
    evidence = []
    duplicates = Counter()
    conflicts = []
    for index, row in enumerate(rows, 1):
        origin = f"{path}, record {index}"
        try:
            game = _game(row, from_csv=from_csv)
            game_id = game["game_id"]
            memberships = _array(row.get("memberships"), "memberships", from_csv=from_csv, optional=True)
            for number, item in enumerate(memberships, 1):
                evidence.append((_membership(item, game_id, from_csv=from_csv), f"{origin}, membership {number}"))

            if game_id in games:
                duplicates[game_id] += 1
                fields = _merge_game(games[game_id], game)
                if fields:
                    conflicts.append({"game_id": game_id, "input_record": index, "fields": fields})
            else:
                games[game_id] = game
        except CatalogError as error:
            raise CatalogError(f"{origin}: {error}") from error

    if memberships_path is not None:
        from_csv = memberships_path.suffix.lower() == ".csv"
        for index, row in enumerate(_read_rows(memberships_path), 1):
            origin = f"{memberships_path}, record {index}"
            try:
                evidence.append((_membership(row, None, from_csv=from_csv), origin))
            except CatalogError as error:
                raise CatalogError(f"{origin}: {error}") from error

    memberships = _resolve_memberships(evidence, games)
    matrix = _matrix(games, memberships)
    catalog = list(games.values())
    synthetic = sum(game["synthetic"] for game in catalog)
    report = {
        "contract_version": "0",
        "input_games": len(rows),
        "catalog_games": len(catalog),
        "synthetic_games": synthetic,
        "non_synthetic_games": len(catalog) - synthetic,
        "merged_duplicate_records": sum(duplicates.values()),
        "duplicate_game_ids": dict(duplicates),
        "scalar_conflicts": conflicts,
        "games_without_genres": sum(not game["genres"] for game in catalog),
        "games_without_source_tags": sum(not game["source_tags"] for game in catalog),
        "games_without_memberships": len(catalog) - len({row["game_id"] for row in memberships}),
        "missing_optional_fields": {
            field: sum(game[field] is None for game in catalog)
            for field in ("image_url", "how_to_play")
        },
        "genre_counts": dict(Counter(genre for game in catalog for genre in game["genres"])),
        "membership_observations": len(evidence),
        "membership_rows": len(memberships),
        "membership_rows_without_genre": sum(row["genre_id"] is None for row in memberships),
        "matrix": {
            "genres": len({genre for game in catalog for genre in game["genres"]}),
            "categories": len({row["category_id"] for row in memberships}),
            "cells": len(matrix),
            "confirmed_cells": sum(cell["status"] == "sample_confirmed" for cell in matrix),
            "unobserved_cells": sum(cell["status"] == "unobserved" for cell in matrix),
            "top_20_verified": False,
        },
    }
    return ImportResult(catalog, memberships, matrix, report)
