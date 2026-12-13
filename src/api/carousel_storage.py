"""Additive SQLite schema for the carousel surface and its event journal."""

import base64
import hashlib
import hmac
import json
from uuid import uuid4

from fastapi import HTTPException

from .carousel_ranking import Context

PILOT_EXPERIMENT = "carousel-ux-pilot-v1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS carousel_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT OR IGNORE INTO carousel_settings VALUES ('layout_key', lower(hex(randomblob(32))));
CREATE TABLE IF NOT EXISTS carousel_sessions (
    session_id TEXT PRIMARY KEY,
    profile_id TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    context TEXT NOT NULL,
    experiment_id TEXT,
    variant TEXT,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ended_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS carousel_active_session
    ON carousel_sessions(profile_id, channel) WHERE ended_at IS NULL;
CREATE TABLE IF NOT EXISTS carousel_pilot_notes (
    session_id TEXT PRIMARY KEY REFERENCES carousel_sessions(session_id) ON DELETE CASCADE,
    submitted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ease INTEGER NOT NULL CHECK (ease BETWEEN 1 AND 5),
    obstacle TEXT NOT NULL CHECK (obstacle IN ('none', 'intent', 'navigation', 'information', 'other'))
);
CREATE TABLE IF NOT EXISTS carousel_focus (
    session_id TEXT PRIMARY KEY REFERENCES carousel_sessions(session_id) ON DELETE CASCADE,
    feed TEXT NOT NULL,
    card TEXT,
    request_id TEXT
);
CREATE TABLE IF NOT EXISTS carousel_events (
    sequence INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL,
    profile_id TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES carousel_sessions(session_id) ON DELETE CASCADE,
    ts TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    event_type TEXT NOT NULL CHECK (event_type IN (
        'carousel_impression', 'game_impression', 'feed_open', 'click', 'feedback',
        'skip', 'undo', 'save', 'launch', 'return', 'discovery_answer', 'session_end'
    )),
    request_id TEXT,
    feed_id TEXT,
    feed_version TEXT,
    feed_position INTEGER,
    game_id TEXT,
    item_position INTEGER,
    algorithm_version TEXT NOT NULL,
    snapshot_id TEXT,
    experiment_id TEXT,
    variant TEXT,
    synthetic INTEGER NOT NULL CHECK (synthetic IN (0, 1)),
    simulated INTEGER NOT NULL DEFAULT 0 CHECK (simulated IN (0, 1)),
    view TEXT,
    impression_id TEXT,
    parent_event_id TEXT,
    reaction TEXT,
    answer TEXT,
    scope TEXT,
    fingerprint TEXT,
    UNIQUE (profile_id, event_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS carousel_impression_once
    ON carousel_events(session_id, request_id, feed_id, coalesce(game_id, ''), event_type)
    WHERE event_type IN ('carousel_impression', 'game_impression');
CREATE UNIQUE INDEX IF NOT EXISTS carousel_compensation_once
    ON carousel_events(profile_id, parent_event_id) WHERE event_type = 'undo';
CREATE INDEX IF NOT EXISTS carousel_profile_events ON carousel_events(profile_id, sequence);
CREATE VIEW IF NOT EXISTS carousel_effective_reactions AS
    SELECT action.* FROM carousel_events AS action
    WHERE action.event_type IN ('feedback', 'skip') AND action.simulated = 0 AND NOT EXISTS (
        SELECT 1 FROM carousel_events AS compensation
        WHERE compensation.profile_id = action.profile_id AND compensation.event_type = 'undo'
            AND compensation.parent_event_id = action.event_id AND compensation.simulated = 0
    );
"""


def profile_reactions(db, profile_id, session_id=None):
    """Project active reactions; the journal keeps both the action and its compensation."""
    rows = db.execute(
        """SELECT event_id, session_id, event_type, game_id, reaction, scope
           FROM carousel_effective_reactions WHERE profile_id = ? AND
                ((scope = 'profile' AND experiment_id IS NOT ?) OR session_id = ?) ORDER BY sequence""",
        (profile_id, PILOT_EXPERIMENT, session_id),
    )
    return rows.fetchall()


def consumed_games(db, profile_id, *, pilot_session_id=None):
    if pilot_session_id is None:
        scope = "experiment_id IS NOT ?"
        value = PILOT_EXPERIMENT
    else:
        scope = "session_id = ?"
        value = pilot_session_id
    return {row[0] for row in db.execute(
        f"""SELECT game_id FROM carousel_effective_reactions WHERE profile_id = ? AND {scope}
            UNION SELECT game_id FROM carousel_events
                WHERE profile_id = ? AND event_type = 'game_impression' AND view = 'focus'
                    AND simulated = 0 AND {scope}""",
        (profile_id, value, profile_id, value),
    )}


def has_reaction(db, session, game_id):
    profile_id = session["profile_id"]
    if session["experiment_id"] == PILOT_EXPERIMENT:
        return db.execute(
            "SELECT 1 FROM carousel_effective_reactions WHERE session_id = ? AND game_id = ?",
            (session["session_id"], game_id),
        ).fetchone() is not None
    return db.execute(
        """SELECT 1 FROM carousel_effective_reactions WHERE profile_id = ? AND game_id = ?
               AND experiment_id IS NOT ?
           UNION ALL SELECT 1 FROM events WHERE profile_id = ? AND game_id = ? AND kind = 'feedback'""",
        (profile_id, game_id, PILOT_EXPERIMENT, profile_id, game_id),
    ).fetchone() is not None


def clear_focus(db, profile_id):
    db.execute(
        """DELETE FROM carousel_focus WHERE session_id IN (
               SELECT session_id FROM carousel_sessions WHERE profile_id = ?
           )""",
        (profile_id,),
    )


def session_row(db, profile_id, session_id, *, active=True):
    row = db.execute(
        "SELECT * FROM carousel_sessions WHERE profile_id = ? AND session_id = ?",
        (profile_id, session_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Сессия не найдена.")
    if active and row["ended_at"]:
        raise HTTPException(409, "Сессия завершена. Обновите витрину.")
    return row


def touch_session(db, profile_id, channel, context, algorithm, synthetic, snapshot_id=None):
    row = db.execute(
        "SELECT * FROM carousel_sessions WHERE profile_id = ? AND channel = ? AND ended_at IS NULL",
        (profile_id, channel),
    ).fetchone()
    if row is not None:
        if context is None or Context.model_validate_json(row["context"]) == context:
            return dict(row)
        db.execute(
            "UPDATE carousel_sessions SET ended_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE session_id = ?",
            (row["session_id"],),
        )
        append(db, row, str(uuid4()), "session_end",
               algorithm_version=algorithm, synthetic=synthetic, snapshot_id=snapshot_id)

    experiment, variant = None, None
    if channel == "study":
        experiment = "carousel-rank-v1"
        bucket = hashlib.sha256(f"{experiment}:{profile_id}".encode()).digest()[0] % 2
        variant = "personal" if bucket else "fixed"
    elif channel.startswith("pilot-"):
        experiment, variant = PILOT_EXPERIMENT, channel.removeprefix("pilot-")
    session_id = str(uuid4())
    db.execute(
        """INSERT INTO carousel_sessions
           (session_id, profile_id, channel, context, experiment_id, variant) VALUES (?, ?, ?, ?, ?, ?)""",
        (session_id, profile_id, channel, (context or Context()).model_dump_json(), experiment, variant),
    )
    return dict(session_row(db, profile_id, session_id))


def last_reaction(db, session_id):
    return db.execute(
        """SELECT * FROM carousel_effective_reactions
           WHERE session_id = ? ORDER BY sequence DESC LIMIT 1""",
        (session_id,),
    ).fetchone()


def focus_row(db, session_id):
    row = db.execute("SELECT * FROM carousel_focus WHERE session_id = ?", (session_id,)).fetchone()
    if row is None:
        return None
    return json.loads(row["feed"]), json.loads(row["card"]) if row["card"] else None, row["request_id"]


def pin(db, session_id, feed, card):
    key = str(uuid4())
    db.execute(
        """INSERT INTO carousel_focus (session_id, feed, card, request_id) VALUES (?, ?, ?, ?)
           ON CONFLICT(session_id) DO UPDATE SET feed = excluded.feed, card = excluded.card,
               request_id = excluded.request_id""",
        (session_id, json.dumps(feed), json.dumps(card) if card else None, key),
    )
    return key


def advance_if_current(db, session, game_id):
    db.execute(
        """UPDATE carousel_focus SET card = NULL, request_id = NULL
           WHERE session_id = ? AND json_extract(card, '$.game_id') = ?""",
        (session["session_id"], game_id),
    )
    if session["experiment_id"] != PILOT_EXPERIMENT:
        db.execute(
            "UPDATE profiles SET current_game_id = NULL WHERE profile_id = ? AND current_game_id = ?",
            (session["profile_id"], game_id),
        )


def pack_layout(secret, layout):
    data = base64.urlsafe_b64encode(json.dumps(layout, separators=(",", ":")).encode())
    signature = hmac.new(secret, data, hashlib.sha256).hexdigest()
    return f"{data.decode()}.{signature}"


def unpack_layout(secret, token, session_id):
    try:
        # A token is only parsed after the server signature is verified.
        data, signature = token.rsplit(".", 1)
        expected = hmac.new(secret, data.encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, signature):
            layout = json.loads(base64.urlsafe_b64decode(data))
            if layout["session_id"] == session_id:
                return layout
    except (ValueError, KeyError):
        pass
    raise HTTPException(422, "Макет показа недействителен. Обновите витрину.")


def append(db, session, event_id, event_type, **attributes):
    columns = (
        "request_id", "feed_id", "feed_version", "feed_position", "game_id", "item_position",
        "algorithm_version", "snapshot_id", "synthetic", "view", "impression_id", "parent_event_id",
        "reaction", "answer", "scope", "fingerprint",
    )
    db.execute(
        f"""INSERT INTO carousel_events (event_id, event_type, profile_id, session_id, experiment_id, variant,
                                        {", ".join(columns)})
            VALUES ({", ".join("?" for _ in range(6 + len(columns)))})""",
        (event_id, event_type, session["profile_id"], session["session_id"], session["experiment_id"],
         session["variant"], *(attributes.get(column) for column in columns)),
    )


def existing_event(db, profile_id, event_id):
    return db.execute(
        "SELECT * FROM carousel_events WHERE profile_id = ? AND event_id = ?",
        (profile_id, event_id),
    ).fetchone()


def bound_impression(db, session_id, attributes, event_type):
    is_feed = event_type == "feed_open" or attributes.get("game_id") is None
    kind = "carousel_impression" if is_feed else "game_impression"
    return db.execute(
        """SELECT event_id FROM carousel_events WHERE session_id = ? AND request_id = ? AND feed_id = ?
            AND game_id IS ? AND event_type = ?""",
        (session_id, attributes["request_id"], attributes["feed_id"],
         None if is_feed else attributes["game_id"], kind),
    ).fetchone()


def append_visible(db, session, event_id, event_type, attributes):
    existing = bound_impression(db, session["session_id"], attributes, event_type)
    if existing is not None:
        return existing["event_id"]
    append(db, session, event_id, event_type, **attributes)
    return event_id
