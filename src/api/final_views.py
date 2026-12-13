"""Read-only final jury views; no changes to ranking or event storage."""
from collections import Counter
import csv
from pathlib import Path
import hashlib
import hmac
from math import isfinite

from fastapi import APIRouter
from .carousels import Shelf
from .carousel_ranking import Context

router = APIRouter(prefix="/api")
AXES = (
    ("Логика", ("skills.logic", "mechanics.matching")),
    ("Реакция", ("skills.timing", "skills.precision", "paces.fast")),
    ("Творчество", ("mechanics.construction", "mechanics.item_creation", "mechanics.crafting", "actions.assembly")),
    ("Исследование", ("actions.exploration", "actions.navigation")),
    ("Коллекционирование", ("motivation.collection",)),
    ("Стратегия", ("skills.planning", "mechanics.resources", "sessions.turn_based")),
)

def radar(profile, rows):
    """Mean signed max known score per reacted game, clipped to [0,1] for radius.
    Missing scores are unknown, not zero. Negative evidence stays in signed_value.
    """
    votes = {game: 1 for game in profile["likes"]}
    for game in profile["dislikes"]:
        votes[game] = -1
    result = []
    for label, tags in AXES:
        observed = []
        for game, sign in votes.items():
            row = rows.get(game)
            if row is None:
                continue
            values = [float(row.scores[tag]) for tag in tags
                      if tag in row.scores and tag not in row.unknowns
                      and isfinite(row.scores[tag])]
            if values:
                observed.append(sign * max(0.0, min(1.0, max(values))))
        signed = sum(observed) / len(observed) if observed else None
        result.append({"label": label, "tags": list(tags), "known": len(observed),
                       "total": len(votes), "signed_value": signed,
                       "value": max(0.0, signed) if signed is not None else None})
    return result

@router.get("/profiles/{profile_id}/dashboard")
def profile_dashboard(profile_id: str, shelves: Shelf):
    with shelves.store.connect() as db:
        db.execute("BEGIN")
        state = shelves.store.ranking_state(db, profile_id, shelves.store.profile_row(db, profile_id), shelves.catalog.games)
        session = db.execute(
            "SELECT * FROM carousel_sessions WHERE profile_id=? AND channel='main' AND ended_at IS NULL",
            (profile_id,),
        ).fetchone()
        profile, local, _ = shelves.inputs(db, profile_id, session)
        context = Context.model_validate_json(session["context"]) if session else Context()
        if context.active:
            temporary, current = local, {"surface": "shelves", **context.model_dump(exclude_none=True)}
        elif state.selection.temporary:
            temporary, current = state.session, {"surface": "pick", **state.selection.model_dump(exclude_none=True)}
        else:
            temporary, current = None, None
    rows = {row.game_id: row for row in shelves.modes.artifacts.rows}
    return {"snapshot_id": shelves.snapshot_id, "synthetic": shelves.catalog.synthetic,
            "profile_label": pseudo(shelves.secret, profile_id),
            "algorithm_version": shelves.algorithm_version, "genres": profile["genres"],
            "permanent_counts": {key: len(set(profile[key])) for key in ("likes","dislikes")},
            "session_counts": {key: len(set(temporary[key])) for key in ("likes","dislikes")} if temporary is not None else None,
            "context": current, "permanent": radar(profile, rows),
            "temporary": radar(temporary, rows) if temporary is not None else None}

def pseudo(secret, key):
    return hmac.new(secret, ("export:profile_id:" + key).encode(), hashlib.sha256).hexdigest()[:12]

@router.get("/research/final-overview")
def final_overview(shelves: Shelf):
    rows = shelves.modes.artifacts.rows
    dimensions = sorted({len(row.semantic_embedding) for row in rows if row.semantic_embedding})
    with shelves.store.connect() as db:
        db.execute("BEGIN")
        counts = Counter()
        for row in db.execute("SELECT event_type, reaction, count(*) AS n FROM carousel_events WHERE simulated=0 GROUP BY event_type,reaction"):
            counts[row["reaction"] or row["event_type"]] += row["n"]
        for row in db.execute("SELECT kind, reaction, count(*) AS n FROM events GROUP BY kind,reaction"):
            counts[row["reaction"] or row["kind"]] += row["n"]
        # The older single-card journal has no snapshot or carousel position: preserve unknowns.
        recent = db.execute("""SELECT * FROM (
            SELECT ts, profile_id, event_type AS kind, reaction, game_id, feed_id,
                   item_position, algorithm_version, snapshot_id, synthetic, 'shelves' AS surface
            FROM carousel_events WHERE simulated=0
            UNION ALL
            SELECT created_at, profile_id, kind, reaction, game_id, NULL, NULL, NULL, NULL, NULL, 'pick'
            FROM events
            ) ORDER BY ts DESC LIMIT 100""").fetchall()
        profile_count = db.execute("SELECT count(*) FROM profiles").fetchone()[0]
    journal = []
    for row in recent:
        item = dict(row)
        item["profile_id"] = pseudo(shelves.secret, item["profile_id"])
        game = shelves.catalog.games.get(item["game_id"])
        item["title"] = game.title if game else None
        journal.append(item)
    return {"snapshot_id": shelves.snapshot_id, "synthetic": shelves.catalog.synthetic,
            "algorithm_version": shelves.algorithm_version, "games": len(shelves.catalog.games),
            "genres": len(shelves.catalog.genres), "semantic_rows": sum(bool(r.semantic_embedding) for r in rows),
            "embedding_dimensions": dimensions, "aspect_games": sum(bool(r["aspects"]) for r in shelves.evidence.values()),
            "profiles": profile_count, "counts": dict(counts), "recent": journal,
            "source": "local_observed_unclassified", "human_pilot": None}

@router.get("/research/carousel-benchmark")
def carousel_benchmark():
    directory = Path(__file__).resolve().parents[2] / "data" / "experiments" / "stage6"
    with (directory / "summary.csv").open(encoding="utf-8", newline="") as stream:
        summary = list(csv.DictReader(stream))
    with (directory / "by_profile.csv").open(encoding="utf-8", newline="") as stream:
        by_profile = list(csv.DictReader(stream))
    return {"source": "historical_synthetic_stage6", "synthetic": True,
            "holdout_previously_used": True, "profiles": len({r["case"] for r in by_profile if not r["case"].startswith("session-")}),
            "session_cases": len({r["case"] for r in by_profile if r["case"].startswith("session-")}),
            "summary": summary, "by_profile": by_profile}
