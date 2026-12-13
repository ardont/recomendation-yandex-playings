import json
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException

from . import carousel_storage
from .modes import ModeRecommender, ModeSelection, ModeState, valid_mode
from .ranking import Explanation, Profile, RecentFeedback

SCHEMA = """
BEGIN;
CREATE TABLE IF NOT EXISTS profiles (
    profile_id TEXT PRIMARY KEY,
    current_game_id TEXT,
    started INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS preferences (
    profile_id TEXT PRIMARY KEY REFERENCES profiles(profile_id) ON DELETE CASCADE,
    genres TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS events (
    sequence INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL,
    profile_id TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('impression', 'feedback', 'launch')),
    game_id TEXT NOT NULL,
    reaction TEXT CHECK (reaction IN ('like', 'dislike')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK ((kind = 'feedback') = (reaction IS NOT NULL)),
    UNIQUE (profile_id, event_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS single_impression_and_feedback
    ON events(profile_id, game_id, kind) WHERE kind IN ('impression', 'feedback');
CREATE TABLE IF NOT EXISTS saved_games (
    profile_id TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
    game_id TEXT NOT NULL,
    feedback_sequence INTEGER NOT NULL REFERENCES events(sequence) ON DELETE CASCADE,
    PRIMARY KEY (profile_id, game_id)
);
CREATE TABLE IF NOT EXISTS active_modes (
    profile_id TEXT PRIMARY KEY REFERENCES profiles(profile_id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    settings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mode_feedback (
    feedback_sequence INTEGER PRIMARY KEY REFERENCES events(sequence) ON DELETE CASCADE,
    session_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS recommendation_explanations (
    impression_sequence INTEGER PRIMARY KEY REFERENCES events(sequence) ON DELETE CASCADE,
    explanation TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS product_telemetry (
 profile_id TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
 event_id TEXT NOT NULL, visit_id TEXT NOT NULL, kind TEXT NOT NULL,
 surface TEXT NOT NULL DEFAULT 'shelves', game_id TEXT,
 elapsed_ms REAL, duration_ms REAL, core_event_id TEXT, session_id TEXT,
 cohort TEXT NOT NULL, snapshot_id TEXT, algorithm_version TEXT NOT NULL,
 synthetic INTEGER NOT NULL,
 ts TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
 PRIMARY KEY(profile_id,event_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS product_core_once ON product_telemetry(profile_id,core_event_id) WHERE core_event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS product_visit_idx ON product_telemetry(profile_id,visit_id);
""" + carousel_storage.SCHEMA + """
COMMIT;
"""


@dataclass
class RankingState:
    selection: ModeSelection
    profile: Profile
    session: Profile
    excluded: set[str]
    feedback: RecentFeedback | None
    just_rated: bool


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
        with self.connect(write=True) as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(carousel_events)")}
            if "snapshot_id" not in columns:
                db.execute("ALTER TABLE carousel_events ADD COLUMN snapshot_id TEXT")
            telemetry_columns = {row["name"] for row in db.execute("PRAGMA table_info(product_telemetry)")}
            if "surface" not in telemetry_columns:
                db.execute("ALTER TABLE product_telemetry ADD COLUMN surface TEXT NOT NULL DEFAULT 'shelves'")
            if "game_id" not in telemetry_columns:
                db.execute("ALTER TABLE product_telemetry ADD COLUMN game_id TEXT")

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    def create_profile(self) -> str:
        profile_id = str(uuid4())
        with self.connect(write=True) as db:
            db.execute("INSERT INTO profiles (profile_id) VALUES (?)", (profile_id,))
            db.execute("INSERT INTO preferences (profile_id) VALUES (?)", (profile_id,))
        return profile_id

    def get_profile(self, profile_id: str) -> dict:
        with self.connect() as db:
            row = self.profile_row(db, profile_id)
        return {
            "profile_id": profile_id,
            "genres": json.loads(row["genres"]),
            "started": bool(row["started"]),
        }

    def set_genres(self, profile_id: str, genres: list[str]) -> list[str]:
        genres = list(dict.fromkeys(genres))
        with self.connect(write=True) as db:
            row = self.profile_row(db, profile_id)
            previous_genres = json.loads(row["genres"])
            if set(previous_genres) == set(genres):
                return previous_genres
            db.execute(
                "UPDATE preferences SET genres = ? WHERE profile_id = ?",
                (json.dumps(genres, ensure_ascii=False), profile_id),
            )
            db.execute(
                "UPDATE profiles SET current_game_id = NULL WHERE profile_id = ?",
                (profile_id,),
            )
            carousel_storage.clear_focus(db, profile_id)
        return genres

    def mode(self, profile_id: str, recommender: ModeRecommender) -> ModeState:
        with self.connect() as db:
            db.execute("BEGIN")
            row = self.profile_row(db, profile_id)
            selection = self.mode_selection(row)
            shown = self.shown_games(db, profile_id)
            options = recommender.options(json.loads(row["genres"]), shown, selection)
            return ModeState(selection=selection, options=options)

    def set_mode(
        self, profile_id: str, selection: ModeSelection, recommender: ModeRecommender
    ) -> None:
        with self.connect(write=True) as db:
            row = self.profile_row(db, profile_id)
            current = self.mode_selection(row)
            if selection == current:
                return
            shown = self.shown_games(db, profile_id)
            options = recommender.options(json.loads(row["genres"]), shown, current)
            if not valid_mode(selection, options):
                raise HTTPException(422, "Выберите доступные параметры для этого режима.")

            if not selection.temporary:
                db.execute("DELETE FROM active_modes WHERE profile_id = ?", (profile_id,))
            else:
                session_id = row["mode_session_id"] if current.theme == selection.theme else None
                db.execute(
                    """INSERT INTO active_modes (profile_id, session_id, settings) VALUES (?, ?, ?)
                       ON CONFLICT(profile_id) DO UPDATE SET
                           session_id = excluded.session_id, settings = excluded.settings""",
                    (profile_id, session_id or str(uuid4()), selection.model_dump_json()),
                )
            db.execute(
                "UPDATE profiles SET current_game_id = NULL WHERE profile_id = ?", (profile_id,)
            )

    def next_game(
        self, profile_id: str, modes: ModeRecommender
    ) -> tuple[str, Explanation | None] | None:
        with self.connect(write=True) as db:
            row = self.profile_row(db, profile_id)
            current = row["current_game_id"]
            if current is not None and current in modes.catalog.games:
                saved = db.execute(
                    """SELECT explanation FROM recommendation_explanations
                       JOIN events ON sequence = impression_sequence
                       WHERE profile_id = ? AND game_id = ? AND kind = 'impression'""",
                    (profile_id, current),
                ).fetchone()
                return current, Explanation.model_validate_json(saved["explanation"]) if saved else None

            state = self.ranking_state(db, profile_id, row, modes.catalog.games)
            recommendation = modes.recommend(
                state.selection, state.profile, state.session, state.excluded,
                state.feedback if state.just_rated else None,
            )
            current = None
            if recommendation is not None:
                current, explanation = recommendation
                sequence = self.append_event(db, profile_id, "impression", current)
                db.execute(
                    "INSERT INTO recommendation_explanations VALUES (?, ?)",
                    (sequence, explanation.model_dump_json()),
                )
            db.execute(
                "UPDATE profiles SET current_game_id = ?, started = 1 WHERE profile_id = ?",
                (current, profile_id),
            )
            return recommendation

    def research_state(self, profile_id: str, game_ids: Collection[str]) -> RankingState:
        with self.connect() as db:
            db.execute("BEGIN")
            return self.ranking_state(db, profile_id, self.profile_row(db, profile_id), game_ids)

    def ranking_state(
        self, db: sqlite3.Connection, profile_id: str, row: sqlite3.Row, game_ids: Collection[str],
    ) -> RankingState:
        selection = self.mode_selection(row)
        profile: Profile = {"genres": json.loads(row["genres"]), "likes": [], "dislikes": []}
        session: Profile = {"genres": [], "likes": [], "dislikes": []}
        excluded = set()
        feedback = None
        just_rated = False
        events = db.execute(
            """SELECT kind, game_id, reaction, mode_feedback.session_id FROM events
               LEFT JOIN mode_feedback ON mode_feedback.feedback_sequence = events.sequence
               WHERE profile_id = ? AND kind IN ('impression', 'feedback') ORDER BY sequence""",
            (profile_id,),
        )
        for kind, game_id, reaction, session_id in events:
            if kind == "impression":
                excluded.add(game_id)
                just_rated = False
            elif game_id in game_ids:
                key = "likes" if reaction == "like" else "dislikes"
                if session_id is None:
                    profile[key].append(game_id)
                elif session_id == row["mode_session_id"]:
                    session[key].append(game_id)
                if session_id == row["mode_session_id"]:
                    feedback = RecentFeedback(game_id, reaction, selection.temporary)
                    just_rated = True
        excluded.update(carousel_storage.consumed_games(db, profile_id))
        for event in carousel_storage.profile_reactions(db, profile_id):
            if event["scope"] != "profile" or event["reaction"] is None or event["game_id"] not in game_ids:
                continue
            key = "likes" if event["reaction"] == "like" else "dislikes"
            if event["game_id"] not in profile[key]:
                profile[key].append(event["game_id"])
        return RankingState(selection, profile, session, excluded, feedback, just_rated)

    def feedback(
        self, profile_id: str, game_id: str, reaction: str, event_id: str | None
    ) -> None:
        with self.connect(write=True) as db:
            row = self.profile_row(db, profile_id)
            if self.repeated_event(db, profile_id, event_id, "feedback", game_id, reaction):
                return
            previous = db.execute(
                "SELECT reaction FROM events WHERE profile_id = ? AND game_id = ? AND kind = 'feedback'",
                (profile_id, game_id),
            ).fetchone()
            if previous is not None and previous["reaction"] == reaction:
                return
            if row["current_game_id"] != game_id:
                raise HTTPException(409, "Карточка уже сменилась. Обновите подбор.")
            sequence = self.append_event(db, profile_id, "feedback", game_id, event_id, reaction)
            if row["mode_session_id"] is not None:
                db.execute(
                    "INSERT INTO mode_feedback (feedback_sequence, session_id) VALUES (?, ?)",
                    (sequence, row["mode_session_id"]),
                )
            if reaction == "like":
                db.execute(
                    "INSERT INTO saved_games (profile_id, game_id, feedback_sequence) VALUES (?, ?, ?)",
                    (profile_id, game_id, sequence),
                )
            db.execute("UPDATE profiles SET current_game_id = NULL WHERE profile_id = ?", (profile_id,))

    def saved(self, profile_id: str) -> list[str]:
        with self.connect() as db:
            self.profile_row(db, profile_id)
            return [
                row["game_id"]
                for row in db.execute(
                    """SELECT game_id FROM (
                           SELECT saved_games.game_id, created_at AS ts FROM saved_games
                           JOIN events ON events.sequence = feedback_sequence
                           WHERE saved_games.profile_id = ?
                           UNION ALL
                           SELECT game_id, ts FROM carousel_events
                           WHERE profile_id = ? AND event_type = 'save' AND simulated = 0
                           UNION ALL
                           SELECT game_id, ts FROM carousel_effective_reactions
                           WHERE profile_id = ? AND reaction = 'like'
                       ) GROUP BY game_id ORDER BY max(ts) DESC, game_id""",
                    (profile_id, profile_id, profile_id),
                )
            ]

    def events(self, profile_id: str) -> list[sqlite3.Row]:
        with self.connect() as db:
            self.profile_row(db, profile_id)
            return db.execute(
                """SELECT event_id, kind, game_id, reaction, created_at FROM (
                       SELECT event_id, kind, game_id, reaction, created_at, sequence FROM events
                       WHERE profile_id = ?
                       UNION ALL
                       SELECT e.event_id,
                           CASE e.event_type WHEN 'game_impression' THEN 'impression' ELSE e.event_type END,
                           coalesce(e.game_id, parent.game_id), e.reaction, e.ts, e.sequence
                       FROM carousel_events AS e
                       LEFT JOIN carousel_events AS parent
                           ON parent.profile_id = e.profile_id AND parent.event_id = e.parent_event_id
                       WHERE e.profile_id = ? AND e.simulated = 0 AND e.event_type IN
                           ('game_impression', 'feedback', 'skip', 'undo', 'save', 'launch')
                   ) ORDER BY created_at DESC, sequence DESC""",
                (profile_id, profile_id),
            ).fetchall()

    def launch(self, profile_id: str, game_id: str, event_id: str | None) -> None:
        with self.connect(write=True) as db:
            self.profile_row(db, profile_id)
            if self.repeated_event(db, profile_id, event_id, "launch", game_id):
                return
            shown = db.execute(
                """SELECT 1 FROM events WHERE profile_id = ? AND game_id = ? AND kind = 'impression'
                   UNION ALL
                   SELECT 1 FROM carousel_events WHERE profile_id = ? AND game_id = ? AND simulated = 0
                       AND event_type IN ('game_impression', 'save')
                   UNION ALL
                   SELECT 1 FROM carousel_effective_reactions WHERE profile_id = ? AND game_id = ?
                       AND reaction = 'like'""",
                (profile_id, game_id, profile_id, game_id, profile_id, game_id),
            ).fetchone()
            if shown is None:
                raise HTTPException(409, "Сначала откройте карточку этой игры.")
            self.append_event(db, profile_id, "launch", game_id, event_id)

    def reset(self, profile_id: str) -> None:
        with self.connect(write=True) as db:
            self.profile_row(db, profile_id)
            db.execute("DELETE FROM carousel_sessions WHERE profile_id = ?", (profile_id,))
            db.execute("DELETE FROM events WHERE profile_id = ?", (profile_id,))
            db.execute("DELETE FROM active_modes WHERE profile_id = ?", (profile_id,))
            db.execute("UPDATE preferences SET genres = '[]' WHERE profile_id = ?", (profile_id,))
            db.execute(
                "UPDATE profiles SET current_game_id = NULL, started = 0 WHERE profile_id = ?",
                (profile_id,),
            )

    @staticmethod
    def profile_row(db: sqlite3.Connection, profile_id: str) -> sqlite3.Row:
        row = db.execute(
            """SELECT profiles.current_game_id, profiles.started, preferences.genres,
                      active_modes.session_id AS mode_session_id, active_modes.settings AS mode_settings
               FROM profiles JOIN preferences USING (profile_id)
               LEFT JOIN active_modes USING (profile_id) WHERE profile_id = ?""",
            (profile_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Профиль не найден.")
        return row

    @staticmethod
    def mode_selection(row: sqlite3.Row) -> ModeSelection:
        settings = row["mode_settings"]
        return ModeSelection.model_validate_json(settings) if settings else ModeSelection()

    @staticmethod
    def shown_games(db: sqlite3.Connection, profile_id: str) -> set[str]:
        return {
            row["game_id"]
            for row in db.execute(
                "SELECT game_id FROM events WHERE profile_id = ? AND kind = 'impression'",
                (profile_id,),
            )
        }

    @staticmethod
    def repeated_event(
        db: sqlite3.Connection,
        profile_id: str,
        event_id: str | None,
        kind: str,
        game_id: str,
        reaction: str | None = None,
    ) -> bool:
        if event_id is None:
            return False
        previous = db.execute(
            "SELECT kind, game_id, reaction FROM events WHERE profile_id = ? AND event_id = ?",
            (profile_id, event_id),
        ).fetchone()
        if previous is None:
            return False
        if tuple(previous) != (kind, game_id, reaction):
            raise HTTPException(409, "Идентификатор уже использован для другого события.")
        return True

    @staticmethod
    def append_event(
        db: sqlite3.Connection,
        profile_id: str,
        kind: str,
        game_id: str,
        event_id: str | None = None,
        reaction: str | None = None,
    ) -> int:
        cursor = db.execute(
            "INSERT INTO events (profile_id, kind, game_id, event_id, reaction) VALUES (?, ?, ?, ?, ?)",
            (profile_id, kind, game_id, event_id or str(uuid4()), reaction),
        )
        return cursor.lastrowid
