import json
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException

from .ranking import Profile, Ranker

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
COMMIT;
"""


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)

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
        return genres

    def next_game(
        self, profile_id: str, game_ids: Collection[str], ranker: Ranker
    ) -> str | None:
        with self.connect(write=True) as db:
            row = self.profile_row(db, profile_id)
            current = row["current_game_id"]
            if current is not None and current in game_ids:
                return current

            profile: Profile = {"genres": json.loads(row["genres"]), "likes": [], "dislikes": []}
            excluded = set()
            events = db.execute(
                """SELECT kind, game_id, reaction FROM events
                   WHERE profile_id = ? AND kind IN ('impression', 'feedback')
                   ORDER BY sequence""",
                (profile_id,),
            )
            for kind, game_id, reaction in events:
                if kind == "impression":
                    excluded.add(game_id)
                elif game_id in game_ids:
                    profile["likes" if reaction == "like" else "dislikes"].append(game_id)

            ranked = ranker.rank(profile, excluded, limit=1)
            current = ranked[0]["game_id"] if ranked else None
            if ranked:
                if current not in game_ids or current in excluded:
                    raise RuntimeError(f"Рекомендатель вернул недоступную игру {current!r}")
                self.append_event(db, profile_id, "impression", current)
            db.execute(
                "UPDATE profiles SET current_game_id = ?, started = 1 WHERE profile_id = ?",
                (current, profile_id),
            )
            return current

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
                    "SELECT game_id FROM saved_games WHERE profile_id = ? ORDER BY feedback_sequence DESC",
                    (profile_id,),
                )
            ]

    def events(self, profile_id: str) -> list[sqlite3.Row]:
        with self.connect() as db:
            self.profile_row(db, profile_id)
            return db.execute(
                """SELECT event_id, kind, game_id, reaction, created_at FROM events
                   WHERE profile_id = ? ORDER BY sequence DESC""",
                (profile_id,),
            ).fetchall()

    def launch(self, profile_id: str, game_id: str, event_id: str | None) -> None:
        with self.connect(write=True) as db:
            self.profile_row(db, profile_id)
            if self.repeated_event(db, profile_id, event_id, "launch", game_id):
                return
            shown = db.execute(
                "SELECT 1 FROM events WHERE profile_id = ? AND game_id = ? AND kind = 'impression'",
                (profile_id, game_id),
            ).fetchone()
            if shown is None:
                raise HTTPException(409, "Сначала откройте карточку этой игры.")
            self.append_event(db, profile_id, "launch", game_id, event_id)

    def reset(self, profile_id: str) -> None:
        with self.connect(write=True) as db:
            self.profile_row(db, profile_id)
            db.execute("DELETE FROM events WHERE profile_id = ?", (profile_id,))
            db.execute("UPDATE preferences SET genres = '[]' WHERE profile_id = ?", (profile_id,))
            db.execute(
                "UPDATE profiles SET current_game_id = NULL, started = 0 WHERE profile_id = ?",
                (profile_id,),
            )

    @staticmethod
    def profile_row(db: sqlite3.Connection, profile_id: str) -> sqlite3.Row:
        row = db.execute(
            """SELECT profiles.current_game_id, profiles.started, preferences.genres
               FROM profiles JOIN preferences USING (profile_id) WHERE profile_id = ?""",
            (profile_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Профиль не найден.")
        return row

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
