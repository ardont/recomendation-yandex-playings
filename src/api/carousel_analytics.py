"""Descriptive analytics on visible events, with separate simulation and keyed export."""

import csv
import hashlib
import hmac
import io
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import Response

from .carousels import Shelf

FIELDS = (
    "event_id", "ts", "profile_id", "session_id", "request_id", "event_type", "feed_id",
    "feed_version", "feed_position", "game_id", "item_position", "algorithm_version", "snapshot_id",
    "experiment_id", "variant", "synthetic", "simulated", "impression_id", "parent_event_id",
    "view", "reaction", "answer", "scope",
)
PRIVATE_KEYS = ("profile_id", "session_id", "request_id", "event_id", "impression_id", "parent_event_id")
VISIBLE = {"carousel_impression", "game_impression"}
OUTCOMES = ("launch", "confirmed")
MIN_RATE_SAMPLE = 5


def collect_events(shelves, source):
    if source == "simulated":
        path = os.environ.get("RECO_ANALYTICS_SIMULATION_PATH")
        if not path:
            return []
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
        if any(row.get("simulated") is not True for row in rows):
            raise ValueError("Файл симуляции должен содержать только записи simulated=true.")
        return sorted(rows, key=lambda row: row["ts"])
    with shelves.store.connect() as db:
        return [dict(row) for row in db.execute(
            f"""SELECT {", ".join(FIELDS)}, started_at
                FROM carousel_events JOIN (
                    SELECT session_id, started_at FROM carousel_sessions
                ) USING (session_id) WHERE simulated = 0 ORDER BY sequence"""
        )]


def as_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def rate(numerator, denominator):
    return numerator / denominator if denominator >= MIN_RATE_SAMPLE else None


def journeys(rows):
    sessions = defaultdict(list)
    for row in rows:
        sessions[row["session_id"]].append(row)
    samples = {
        outcome: {"times": [], "cards": [], "within": {5: 0, 10: 0}} for outcome in OUTCOMES
    }
    eligible = 0
    for events in sessions.values():
        reached = {event["event_type"] for event in events}
        if not reached.intersection(VISIBLE | {"click", "feed_open", "launch", "discovery_answer", "save", "feedback", "skip"}):
            continue
        eligible += 1
        reviewed = set()
        found = set()
        started = as_time(events[0].get("started_at") or events[0]["ts"])
        for event in events:
            kind = event["event_type"]
            if kind == "game_impression":
                reviewed.add(event["game_id"])
            if kind == "launch":
                outcome = "launch"
            elif kind == "discovery_answer" and event["answer"] == "yes":
                outcome = "confirmed"
            else:
                continue
            if outcome in found:
                continue
            found.add(outcome)
            result = samples[outcome]
            count = len(reviewed)
            result["cards"].append(count)
            result["times"].append(max(0, (as_time(event["ts"]) - started).total_seconds()))
            for budget in result["within"]:
                result["within"][budget] += count <= budget
    return {
        "eligible_sessions": eligible,
        **{
            outcome: {
                "count": len(sample["cards"]), "without_outcome": eligible - len(sample["cards"]),
                "median_visible_games": median(sample["cards"]) if sample["cards"] else None,
                "median_seconds": round(median(sample["times"]), 3) if sample["times"] else None,
                "success_at": {str(k): {"count": total, "rate": rate(total, eligible)}
                               for k, total in sample["within"].items()},
            }
            for outcome, sample in samples.items()
        },
    }


def feed_metrics(rows):
    undone = {row["parent_event_id"] for row in rows if row["event_type"] == "undo"}
    groups = defaultdict(list)
    for row in rows:
        if row.get("feed_id"):
            groups[(row["feed_id"], row["feed_version"], row["algorithm_version"])].append(row)
    output = []
    for (feed_id, version, algorithm), events in sorted(groups.items()):
        counts = Counter(row["event_type"] for row in events)
        seen = {row["event_id"] for row in events if row["event_type"] == "game_impression"}
        parent_sets = defaultdict(set)
        unattributed = Counter()
        for row in events:
            kind = row["event_type"]
            if kind == "feedback":
                if row["event_id"] in undone:
                    continue
                kind = row["reaction"]
            if kind not in {"click", "launch", "save", "like", "dislike"}:
                continue
            if row["impression_id"] in seen:
                parent_sets[kind].add(row["impression_id"])
            else:
                unattributed[kind] += 1
        output.append({
            "feed_id": feed_id, "feed_version": version, "algorithm_version": algorithm,
            "events": dict(counts),
            "carousel_positions": dict(Counter(row["feed_position"] for row in events
                                               if row["event_type"] == "carousel_impression")),
            "item_positions": dict(Counter(row["item_position"] for row in events
                                           if row["event_type"] == "game_impression")),
            "profiles": len({row["profile_id"] for row in events if row["event_type"] in VISIBLE}),
            "sessions": len({row["session_id"] for row in events if row["event_type"] in VISIBLE}),
            "rates": {
                kind: {
                    "rate": rate(len(parent_sets[kind]), len(seen)),
                    "attributed_impressions": len(parent_sets[kind]),
                    "unattributed_actions": unattributed[kind], "game_impressions": len(seen),
                } for kind in ("click", "launch", "save", "like", "dislike")
            },
        })
    return output


def summary(rows, source):
    variants = defaultdict(list)
    for row in rows:
        if row.get("experiment_id"):
            variants[(row["experiment_id"], row["variant"])].append(row)
    return {
        "source": source, "counts": dict(Counter(row["event_type"] for row in rows)),
        "synthetic_catalog_events": sum(bool(row["synthetic"]) for row in rows),
        "discovery": journeys(rows), "feeds": feed_metrics(rows),
        "variants": [{"experiment_id": experiment, "variant": variant, **journeys(events)}
                     for (experiment, variant), events in sorted(variants.items())],
    }


def anonymize(rows, secret):
    for row in rows:
        output = {key: row.get(key) for key in FIELDS}
        for key in PRIVATE_KEYS:
            if output[key]:
                namespace = "event_id" if key.endswith("event_id") or key == "impression_id" else key
                output[key] = hmac.new(secret, f"export:{namespace}:{output[key]}".encode(), hashlib.sha256).hexdigest()[:24]
        for key in ("synthetic", "simulated"):
            output[key] = bool(output[key])
        yield output


router = APIRouter(prefix="/api/research/carousel-analytics")
Source = Literal["observed", "simulated"]
CatalogSource = Literal["all", "real", "synthetic"]


def get_events(shelves, source, catalog="all"):
    rows = collect_events(shelves, source)
    if catalog == "all":
        return rows
    return [row for row in rows if bool(row["synthetic"]) == (catalog == "synthetic")]


@router.get("")
def analytics(shelves: Shelf, source: Source = "observed", catalog: CatalogSource = "all"):
    return {**summary(get_events(shelves, source, catalog), source), "catalog": catalog}


@router.get("/export")
def export(shelves: Shelf, source: Source = "observed", format: Literal["csv", "json"] = "csv",
           catalog: CatalogSource = "all"):
    rows = list(anonymize(get_events(shelves, source, catalog), shelves.secret))
    headers = {
        "Content-Disposition": f'attachment; filename="carousel-{source}.{format}"',
        "Cache-Control": "no-store",
    }
    if format == "json":
        return Response(json.dumps(rows, ensure_ascii=False), media_type="application/json", headers=headers)
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS)
    writer.writeheader()
    for row in rows:
        # Keep imported game and model strings inert in spreadsheet applications.
        safe_row = {key: "'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r"))
                    else value for key, value in row.items()}
        writer.writerow(safe_row)
    return Response(output.getvalue(), media_type="text/csv", headers=headers)


@router.get("/pilot-export")
def pilot_export(shelves: Shelf):
    with shelves.store.connect() as db:
        notes = db.execute(
            """SELECT profile_id, session_id, variant, submitted_at, ease, obstacle
               FROM carousel_pilot_notes JOIN carousel_sessions USING (session_id)
               ORDER BY submitted_at"""
        ).fetchall()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("profile_id", "session_id", "variant", "submitted_at", "ease", "obstacle"))
    for note in notes:
        ids = next(anonymize([dict(note)], shelves.secret))
        writer.writerow((ids["profile_id"], ids["session_id"], note["variant"],
                         note["submitted_at"], note["ease"], note["obstacle"]))
    return Response(output.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="carousel-pilot-feedback.csv"', "Cache-Control": "no-store",
    })
