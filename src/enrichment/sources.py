"""Accept local evidence records and assign content-addressed references."""

import hashlib
import math
import re
import unicodedata
from datetime import datetime

from src.ingestion.catalog import CatalogError, _collected_at, _id, _text
from src.recommender.io import read_json
from src.taxonomy.induction import json_hash


SESSION_FIELDS = ("startup_minutes", "round_minutes", "can_resume")
WORDS = re.compile(r"[^\W_]+")


def _records(path, games):
    rows = read_json(path) if path is not None else []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise CatalogError("Evidence input must be a JSON array of records")
    for row in rows:
        game_id = _id(row.get("game_id"))
        if game_id not in games:
            raise CatalogError(f"Unknown evidence game_id: {game_id!r}")
        if row.get("synthetic") is not games[game_id]["synthetic"]:
            raise CatalogError(f"{game_id}: evidence synthetic flag must match the game")
        yield game_id, row


def _provenance(row):
    timestamp = _collected_at(row.get("timestamp"))
    if "T" not in timestamp:
        raise CatalogError("Evidence timestamp requires a time and timezone")
    details = {
        "source_ref": _text(row.get("source_ref"), "source_ref"),
        "timestamp": timestamp,
        "synthetic": row["synthetic"],
    }
    if not row["synthetic"]:
        details["permission_ref"] = _text(row.get("permission_ref"), "permission_ref")
    return details


def review_updates(path, games, previous):
    reviews = {game_id: list(revision["inputs"]["reviews"]) for game_id, revision in previous.items()}
    seen = {game_id: {row["sha256"] for row in rows} for game_id, rows in reviews.items()}
    duplicates = ignored = 0
    for game_id, row in _records(path, games):
        details = _provenance(row)
        text = _text(row.get("text"), "review.text")
        tokens = WORDS.findall(unicodedata.normalize("NFKC", text).casefold().replace("ё", "е"))
        if len(set(tokens)) < 2 or len(text) > 4000:
            ignored += 1
            continue
        sha = hashlib.sha256(" ".join(tokens).encode("utf-8")).hexdigest()
        game_seen = seen.setdefault(game_id, set())
        if sha in game_seen:
            duplicates += 1
            continue
        game_seen.add(sha)
        reviews.setdefault(game_id, []).append({**details, "sha256": sha, "text": text})
    return reviews, duplicates, ignored


def session_updates(path, games, previous):
    sessions = {game_id: revision["inputs"]["session_annotation"] for game_id, revision in previous.items()}
    seen = set()
    for game_id, row in _records(path, games):
        if game_id in seen:
            raise CatalogError(f"{game_id}: duplicate session annotation")
        seen.add(game_id)
        kind = row.get("source_kind")
        if kind not in ("manual", "telemetry"):
            raise CatalogError(f"{game_id}: session source_kind must be manual or telemetry")
        properties = {}
        for field in SESSION_FIELDS:
            value = row.get(field)
            if value is not None:
                if field == "can_resume":
                    valid = type(value) is bool
                else:
                    valid = type(value) in (int, float) and 0 <= value < math.inf
                    valid = valid and (field == "startup_minutes" or value > 0)
                if not valid:
                    raise CatalogError(f"{game_id}: invalid session property {field}")
            properties[field] = value
        sessions[game_id] = {**_provenance(row), "source_kind": kind, **properties}
    return sessions


def session_properties(session):
    result = {field: session.get(field) if session else None for field in SESSION_FIELDS}
    result["source_kind"] = session["source_kind"] if any(v is not None for v in result.values()) else None
    return result


def evidence_sources(game, tags, reviews):
    records = []
    for kind in ("title", "description", "how_to_play"):
        if game.get(kind):
            records.append({
                "kind": kind, "source_ref": game["source_url"], "timestamp": game["collected_at"],
                "synthetic": game["synthetic"], "text": game[kind],
            })
    for tag in tags:
        records.append({
            "kind": "source_tags", "source_ref": tag["source_url"], "timestamp": game["collected_at"],
            "synthetic": game["synthetic"], "text": tag["title"], "source_tag_id": tag["tag_id"],
        })
    records.extend({"kind": "reviews", **review} for review in reviews)
    return {
        f"{row['kind']}:{json_hash(row)}": row
        for row in records
    }


def updated_at(game, reviews, session, previous):
    dates = [game["collected_at"], *(row["timestamp"] for row in reviews)]
    if session:
        dates.append(session["timestamp"])
    if previous:
        dates.append(previous)
    timestamps = [date if "T" in date else f"{date}T00:00:00Z" for date in dates]
    return max(timestamps, key=datetime.fromisoformat)
