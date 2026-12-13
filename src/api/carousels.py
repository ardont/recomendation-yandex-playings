"""Product carousel HTTP contract and transactional feed navigation."""

import hashlib
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from src.recommender.modes import TOPICS

from . import carousel_storage as history
from .carousel_demo import EnrichmentDemo
from .carousel_ranking import Context, ShelfRanker
from .modes import ModeSelection

ShortId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Channel = Literal["main", "study", "pilot-single", "pilot-shelf"]
EventType = Literal[
    "carousel_impression", "game_impression", "feed_open", "click", "feedback", "skip",
    "undo", "save", "launch", "return", "discovery_answer",
]
POSITION_EVENTS = frozenset({
    "carousel_impression", "game_impression", "feed_open", "click", "feedback", "skip", "save", "launch",
})


class SessionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Channel = "main"
    context: Context | None = None


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: ShortId
    session_id: ShortId
    event_type: EventType
    layout_token: str | None = Field(default=None, max_length=32000)
    feed_id: ShortId | None = None
    game_id: ShortId | None = None
    parent_event_id: ShortId | None = None
    reaction: Literal["like", "dislike"] | None = None
    answer: Literal["yes", "no", "skip"] | None = None

    @model_validator(mode="after")
    def validate_event(self):
        layout_event = self.event_type in POSITION_EVENTS
        if layout_event != bool(self.layout_token and self.feed_id):
            raise ValueError("Событие требует соответствующего макета и ленты.")
        if not layout_event and (self.feed_id or self.game_id or self.layout_token):
            raise ValueError("У этого события нет позиции в макете.")
        if layout_event and (self.event_type not in {"carousel_impression", "feed_open"}) != bool(self.game_id):
            raise ValueError("Укажите игру только для события карточки.")
        if bool(self.reaction) != (self.event_type == "feedback"):
            raise ValueError("Укажите реакцию только для feedback.")
        if bool(self.answer) != (self.event_type == "discovery_answer"):
            raise ValueError("Укажите ответ только для discovery_answer.")
        if self.event_type in {"undo", "return"} and not self.parent_event_id:
            raise ValueError("Укажите исходное событие.")
        if self.parent_event_id and self.event_type not in {"undo", "return", "discovery_answer"}:
            raise ValueError("У события нет явно заданного родителя.")
        return self


def empty_profile():
    return {"genres": [], "likes": [], "dislikes": []}


class Carousels:
    def __init__(self, store, modes, evidence, *, snapshot_id=None):
        self.store = store
        self.modes = modes
        self.catalog = modes.catalog
        self.evidence = evidence
        self.snapshot_id = snapshot_id
        self.ranker = ShelfRanker(modes, evidence, verified_catalog=snapshot_id is not None)
        self.demo = EnrichmentDemo()
        self.algorithm_version = self.ranker.algorithm_version
        with self.store.connect() as db:
            self.secret = bytes.fromhex(db.execute(
                "SELECT value FROM carousel_settings WHERE key = 'layout_key'"
            ).fetchone()[0])

    def session(self, profile_id, selection):
        context = selection.context
        if context:
            for field in ("goal", "mood"):
                choice = getattr(context, field)
                if choice is not None and choice not in TOPICS[field]:
                    raise HTTPException(422, "Неизвестный параметр цели или настроения.")
            if context.theme is not None and context.theme not in self.catalog.genres:
                raise HTTPException(422, "Неизвестный жанр.")
        with self.store.connect(write=True) as db:
            self.store.profile_row(db, profile_id)
            session = history.touch_session(
                db, profile_id, selection.channel, context, self.algorithm_version, self.catalog.synthetic, self.snapshot_id,
            )
        return self.session_summary(session)

    @staticmethod
    def session_summary(session):
        if session is None:
            return None
        return {
            "session_id": session["session_id"], "started_at": session["started_at"],
            "context": Context.model_validate_json(session["context"]).model_dump(),
            "experiment_id": session["experiment_id"], "variant": session["variant"],
        }

    def inputs(self, db, profile_id, session):
        row = self.store.profile_row(db, profile_id)
        state = self.store.ranking_state(db, profile_id, row, self.catalog.games)
        local = empty_profile()
        session_id = session["session_id"] if session else None
        for event in history.profile_reactions(db, profile_id, session_id):
            if event["scope"] == "session" and event["reaction"] and event["game_id"] in self.catalog.games:
                local["likes" if event["reaction"] == "like" else "dislikes"].append(event["game_id"])
        if session and session["experiment_id"] == history.PILOT_EXPERIMENT:
            state.excluded.update(history.consumed_games(db, profile_id, pilot_session_id=session_id))
        return state.profile, local, state.excluded

    def rows(self, profile, local, excluded, context, session, *, wide=False):
        items = max(7, len(self.catalog.games)) if wide else 5
        if session and session["channel"] == "pilot-single":
            filters = context.model_dump(include={"goal", "mood"}, exclude_none=True)
            selection = ModeSelection(
                kind="context" if filters or context.time_minutes else "general",
                filters=filters, time_minutes=context.time_minutes,
            )
            results = self.modes.rank(selection, profile, local, excluded)
            return [{
                "feed_id": "pilot-general", "version": "1", "title": "Обычный подбор",
                "scope": "personal", "objective": "Единая персональная выдача.",
                "reasons": ["Общий порядок по профилю."], "score": 0.0, "items": results[:items],
            }] if results else []
        rows = self.ranker.rank(profile, local, excluded, context, limit_rows=8 if wide else 6, limit_items=items)
        if session and session["variant"] == "fixed":
            order = self.ranker.editorial_order
            rows = sorted(rows, key=lambda row: order.get(row["feed_id"], len(order)))
        if context.theme:
            rows = sorted(rows, key=lambda row: row["feed_id"] != "today")
        if session and session["channel"] == "study" and len(rows) > 2:
            # Alternate the lower shelf positions reproducibly for this session in either arm.
            tail = rows[2:]
            offset = hashlib.sha256(session["session_id"].encode()).digest()[0] % len(tail)
            rows = rows[:2] + tail[offset:] + tail[:offset]
        return rows

    def decorate(self, item):
        game = self.catalog.games[item["game_id"]]
        evidence = self.evidence.get(game.game_id)
        duration = evidence["session_properties"] if evidence else None
        return {
            **item, "game": game.model_dump(),
            "session_properties": duration,
            "unknown_duration": game.session_minutes is None and (
                duration is None or duration["round_minutes"] is None or duration["source_kind"] not in {"manual", "telemetry"}
            ),
        }

    def layout(self, session, rows, *, view, request_id=None):
        request_id = request_id or str(uuid4())
        response = {"request_id": request_id, "layout_token": None}
        if self.snapshot_id:
            response["snapshot_id"] = self.snapshot_id
        if session is None:
            return response
        signable = {
            "snapshot_id": self.snapshot_id,
            "request_id": request_id, "session_id": session["session_id"],
            "algorithm_version": self.algorithm_version, "view": view,
            "rows": [{
                "feed_id": row["feed_id"], "version": row["version"], "scope": row["scope"],
                "title": row["title"], "objective": row["objective"],
                "position": row.get("position", index), "item_offset": row.get("item_offset", 0),
                "items": [item["game_id"] for item in row["items"]],
            } for index, row in enumerate(rows, 1)],
        }
        response["layout_token"] = history.pack_layout(self.secret, signable)
        return response

    def browse(self, profile_id, session_id):
        with self.store.connect() as db:
            db.execute("BEGIN")
            if session_id:
                session = history.session_row(db, profile_id, session_id)
            else:
                session = db.execute(
                    "SELECT * FROM carousel_sessions WHERE profile_id = ? AND channel = 'main' AND ended_at IS NULL",
                    (profile_id,),
                ).fetchone()
            profile, local, excluded = self.inputs(db, profile_id, session)
            context = Context.model_validate_json(session["context"]) if session else Context()
            rows = self.rows(profile, local, excluded, context, session)
            surprise = None
            if session and session["channel"] != "pilot-single":
                for feed_id, version in (("surprise", "1"), ("familiar-mechanics", "1"), ("bridge", "fallback-1")):
                    surprise = self.ranker.rank_feed(feed_id, version, profile, local, excluded, context, limit_items=5)
                    if surprise and surprise["items"]:
                        break
            extra_rows = [{**surprise, "position": None}] if surprise and not any(
                row["feed_id"] == surprise["feed_id"] for row in rows
            ) else []
            latest = history.last_reaction(db, session["session_id"]) if session else None
            launch = self.last_launch(db, session["session_id"]) if session else None
        return {
            **self.layout(session, rows + extra_rows, view="browse"), "session": self.session_summary(session),
            "algorithm_version": self.algorithm_version, "synthetic": self.catalog.synthetic,
            "latest_reaction_id": latest["event_id"] if latest else None,
            "last_launch_id": launch, "profile_genres": profile["genres"],
            "surprise": {"feed_id": surprise["feed_id"]} if surprise else None,
            "carousels": [{**row, "items": [self.decorate(item) for item in row["items"]]} for row in rows],
        }

    def saved(self, profile_id, session_id, offset):
        with self.store.connect() as db:
            session = history.session_row(db, profile_id, session_id)
        keys = [key for key in self.store.saved(profile_id) if key in self.catalog.games]
        items = [{"game_id": key} for key in keys[offset:offset+30]]
        row = {
            "feed_id": "saved", "version": "1", "scope": "personal", "position": None, "item_offset": offset,
            "title": "Избранное", "objective": "Сохранённые игры.", "items": items,
        }
        return {
            **self.layout(session, [row], view="saved"), "session": self.session_summary(session),
            "items": [self.decorate(item) for item in items],
            "next_offset": offset + 30 if len(keys) > offset + 30 else None,
        }

    @staticmethod
    def last_launch(db, session_id):
        row = db.execute(
            "SELECT event_id FROM carousel_events WHERE session_id = ? AND event_type = 'launch' ORDER BY sequence DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return row["event_id"] if row else None

    @staticmethod
    def signed_position(layout, feed_id, game_id):
        row = next((row for row in layout["rows"] if row["feed_id"] == feed_id), None)
        if row is None or (game_id is not None and game_id not in row["items"]):
            raise HTTPException(422, "Игра или лента отсутствует в этом макете.")
        return row, {
            "request_id": layout["request_id"], "view": layout["view"],
            "feed_id": feed_id, "feed_version": row["version"], "feed_position": row["position"],
            "game_id": game_id,
            "item_position": row["items"].index(game_id) + 1 + row["item_offset"] if game_id is not None else None,
            "algorithm_version": layout["algorithm_version"], "snapshot_id": layout.get("snapshot_id"),
        }

    def feed_candidates(self, db, session, feed):
        profile, local, excluded = self.inputs(db, session["profile_id"], session)
        context = Context.model_validate_json(session["context"])
        if feed["feed_id"] == "pilot-general" and session["channel"] == "pilot-single":
            rows = self.rows(profile, local, excluded, context, session, wide=True)
            return rows[0] if rows else None
        return self.ranker.rank_feed(feed["feed_id"], feed["version"], profile, local, excluded, context,
                                     limit_items=max(7, len(self.catalog.games)))

    def select_focus(self, db, session, signed_row, game_id):
        candidate = self.feed_candidates(db, session, signed_row)
        by_id = {item["game_id"]: item for item in candidate["items"]} if candidate else {}
        if game_id is None:
            # When opening a row the first still available displayed item is the anchor.
            game_id = next((key for key in signed_row["items"] if key in by_id), None)
            if game_id is None and by_id:
                game_id = next(iter(by_id))
        elif game_id not in by_id:
            raise HTTPException(409, "Карточка уже сменилась. Обновите витрину.")
        feed = {key: value for key, value in signed_row.items() if key != "items"}
        feed["snapshot_id"] = self.snapshot_id
        history.pin(db, session["session_id"], feed, by_id.get(game_id))

    def card(self, profile_id, session_id):
        with self.store.connect(write=True) as db:
            session = history.session_row(db, profile_id, session_id)
            current = history.focus_row(db, session_id)
            if current is None:
                return None
            feed, card, key = current
            # Recalculate the same feed after feedback against the frozen session context.
            if card is None or card["game_id"] not in self.catalog.games or feed.get("snapshot_id") != self.snapshot_id:
                feed["snapshot_id"] = self.snapshot_id
                row = self.feed_candidates(db, session, feed)
                card = row["items"][0] if row and row["items"] else None
                if card:
                    key = history.pin(db, session_id, feed, card)
            latest = history.last_reaction(db, session_id)
            launch = self.last_launch(db, session_id)
        return {
            **self.layout(session, [{**feed, "items": [card]}] if card else [], view="focus", request_id=key),
            "session": self.session_summary(session), "feed": feed, "item": self.decorate(card) if card else None,
            "latest_reaction_id": latest["event_id"] if latest else None, "last_launch_id": launch,
        }

    def record(self, profile_id, event):
        fingerprint = hashlib.sha256(event.model_dump_json().encode()).hexdigest()
        with self.store.connect(write=True) as db:
            session = history.session_row(db, profile_id, event.session_id, active=False)
            prior = history.existing_event(db, profile_id, event.event_id)
            if prior is not None:
                if prior["fingerprint"] != fingerprint:
                    raise HTTPException(409, "Идентификатор уже использован для другого события.")
                return self.event_result(prior["event_id"], prior["event_type"], prior["game_id"])

            kind = event.event_type
            is_impression = kind in {"game_impression", "carousel_impression"}
            if session["ended_at"] and not is_impression:
                raise HTTPException(409, "Сессия завершена. Обновите витрину.")
            attributes = {
                "algorithm_version": self.algorithm_version, "synthetic": self.catalog.synthetic,
                "snapshot_id": self.snapshot_id, "fingerprint": fingerprint, "reaction": event.reaction, "answer": event.answer,
            }
            if event.layout_token:
                layout = history.unpack_layout(self.secret, event.layout_token, event.session_id)
                if layout.get("snapshot_id") != self.snapshot_id:
                    raise HTTPException(409, "Каталог обновился. Обновите витрину.")
                row, position = self.signed_position(layout, event.feed_id, event.game_id)
                attributes.update(position)
                game = self.catalog.games.get(event.game_id) if event.game_id else None
                if event.game_id and game is None:
                    raise HTTPException(404, "Игра отсутствует в текущем каталоге.")
                if game:
                    attributes["synthetic"] = game.synthetic
                if is_impression:
                    event_id = history.append_visible(db, session, event.event_id, kind, attributes)
                    return self.event_result(event_id, kind, event.game_id)
                visible = history.bound_impression(db, event.session_id, attributes, kind)
                attributes["impression_id"] = visible["event_id"] if visible else None
                context = Context.model_validate_json(session["context"])
                temporary = (context.active or row["scope"] == "session"
                             or session["experiment_id"] == history.PILOT_EXPERIMENT)
                attributes["scope"] = "session" if temporary else "profile"
                if kind in {"click", "feed_open"}:
                    self.select_focus(db, session, row, event.game_id)
                elif kind in {"feedback", "skip"}:
                    self.validate_reaction(db, session, event, layout)
                    history.advance_if_current(db, session, event.game_id)
            if event.parent_event_id:
                attributes.update(self.parent_attributes(db, session, event))
            history.append(db, session, event.event_id, kind, **attributes)
        return self.event_result(event.event_id, kind, event.game_id)

    @staticmethod
    def validate_reaction(db, session, event, layout):
        if layout["view"] == "focus":
            focus = history.focus_row(db, event.session_id)
            if focus is None or focus[2] != layout["request_id"]:
                raise HTTPException(409, "Карточка уже сменилась. Обновите подбор.")
        if history.has_reaction(db, session, event.game_id):
            raise HTTPException(409, "Реакция на эту игру уже сохранена.")

    @staticmethod
    def parent_attributes(db, session, event):
        if event.event_type == "undo":
            parent = history.last_reaction(db, event.session_id)
            if parent is None or parent["event_id"] != event.parent_event_id:
                raise HTTPException(409, "Эту реакцию уже нельзя отменить.")
        else:
            parent = history.existing_event(db, session["profile_id"], event.parent_event_id)
            if parent is None or parent["session_id"] != event.session_id or parent["event_type"] != "launch":
                raise HTTPException(422, "Переход не относится к этой сессии.")
        fields = (
            "request_id", "view", "feed_id", "feed_version", "feed_position", "game_id",
            "item_position", "synthetic", "algorithm_version", "snapshot_id", "impression_id", "scope",
        )
        return {key: parent[key] for key in fields} | {"parent_event_id": parent["event_id"]}

    def event_result(self, event_id, kind, game_id):
        game = self.catalog.games.get(game_id) if kind == "launch" else None
        return {"event_id": event_id, "launch_url": game.launch_url if game else None}

    def research(self, profile_id, session_id):
        with self.store.connect() as db:
            db.execute("BEGIN")
            session = history.session_row(db, profile_id, session_id)
            profile, local, excluded = self.inputs(db, profile_id, session)
            feedback = db.execute(
                """SELECT * FROM carousel_effective_reactions WHERE session_id = ?
                   AND event_type = 'feedback' ORDER BY sequence DESC LIMIT 1""", (session_id,),
            ).fetchone()
        context = Context.model_validate_json(session["context"])
        before_profile, before_local = profile, local
        if feedback:
            target = feedback["game_id"]
            excluded.add(target)
            baseline = local if feedback["scope"] == "session" else profile
            key = "likes" if feedback["reaction"] == "like" else "dislikes"
            comparison = {**baseline, key: [item for item in baseline[key] if item != target]}
            if feedback["scope"] == "session":
                before_local = comparison
            else:
                before_profile = comparison
        after = self.rows(profile, local, excluded, context, session)
        before = self.rows(before_profile, before_local, excluded, context, session) if feedback else []
        return {
            "algorithm_version": self.algorithm_version, "session": self.session_summary(session),
            "feedback": {key: feedback[key] for key in ("game_id", "reaction", "scope")} if feedback else None,
            "profile": profile, "session_profile": local,
            "interests": self.modes.engine.interest_details(profile, session=local if context.active else None),
            "previous_interests": self.modes.engine.interest_details(
                before_profile, session=before_local if context.active else None
            ) if feedback else [],
            "before": before, "after": after,
            "games": {key: {"title": game.title, "genres": game.genres} for key, game in self.catalog.games.items()},
            "evidence": list(self.evidence.values()),
        }


def get_shelves(request: Request, response: Response) -> Carousels:
    response.headers["Cache-Control"] = "no-store"
    return request.app.state.shelves


Shelf = Annotated[Carousels, Depends(get_shelves)]
router = APIRouter(prefix="/api/profiles/{profile_id}")


@router.post("/carousel-session")
def session(profile_id: str, selection: SessionSelection, shelves: Shelf):
    return shelves.session(profile_id, selection)


@router.get("/carousels")
def browse(profile_id: str, shelves: Shelf, session_id: ShortId | None = None):
    return shelves.browse(profile_id, session_id)


@router.get("/carousel-card")
def card(profile_id: str, session_id: ShortId, shelves: Shelf):
    return shelves.card(profile_id, session_id)


@router.post("/events")
def record(profile_id: str, event: Event, shelves: Shelf):
    return shelves.record(profile_id, event)


@router.get("/carousel-research")
def research(profile_id: str, session_id: ShortId, shelves: Shelf):
    return shelves.research(profile_id, session_id)


@router.get("/carousel-saved")
def saved(profile_id: str, session_id: ShortId, shelves: Shelf, offset: Annotated[int, Field(ge=0)] = 0):
    return shelves.saved(profile_id, session_id, offset)


class PilotNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: ShortId
    ease: Annotated[int, Field(ge=1, le=5, strict=True)]
    obstacle: Literal["none", "intent", "navigation", "information", "other"]


@router.put("/carousel-pilot-note", status_code=204)
def pilot_note(profile_id: str, note: PilotNote, shelves: Shelf):
    with shelves.store.connect(write=True) as db:
        session = history.session_row(db, profile_id, note.session_id)
        if session["experiment_id"] != history.PILOT_EXPERIMENT:
            raise HTTPException(422, "Форма доступна в пилотном режиме.")
        db.execute(
            """INSERT INTO carousel_pilot_notes (session_id, ease, obstacle) VALUES (?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET ease = excluded.ease, obstacle = excluded.obstacle""",
            (note.session_id, note.ease, note.obstacle),
        )
