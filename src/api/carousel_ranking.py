"""Issue #20 adapter and independent CPU fallback for the product API."""

import json
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from src.recommender.modes import TOPICS

from .catalog import Catalog


class Context(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str | None = None
    mood: str | None = None
    time_minutes: Literal[5, 15, 30] | None = None
    theme: str | None = None

    @property
    def active(self) -> bool:
        return any(self.model_dump().values())


class SessionProperties(BaseModel):
    startup_minutes: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    round_minutes: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    can_resume: bool | None = None
    source_kind: str | None = None


class Aspect(BaseModel):
    tag_id: str
    score: float = Field(allow_inf_nan=False)
    evidence_strength: float | None = Field(default=None, allow_inf_nan=False)
    source_kind: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    sentiment: str | None = None


class GameEvidence(BaseModel):
    game_id: str
    feature_version: str
    taxonomy_version: str | None = None
    updated_at: str
    synthetic: bool
    aspects: list[Aspect]
    session_properties: SessionProperties


def load_evidence(path: Path | None, catalog: Catalog) -> dict[str, dict]:
    evidence = {}
    if path is None:
        return evidence
    with path.open(encoding="utf-8") as source:
        for index, line in enumerate(source, 1):
            if not line.strip():
                continue
            row = GameEvidence.model_validate_json(line)
            if row.game_id in evidence or row.game_id not in catalog.games:
                raise ValueError(f"{path}:{index}: неизвестный или повторный game_id {row.game_id!r}")
            if row.synthetic != catalog.games[row.game_id].synthetic:
                raise ValueError(f"{path}:{index}: маркировка synthetic расходится с каталогом")
            evidence[row.game_id] = row.model_dump()
    return evidence


@dataclass(frozen=True)
class Definition:
    feed_id: str
    title: str
    scope: str
    objective: str
    weights: dict[str, float]


FALLBACK_DEFINITIONS = (
    Definition("for-you", "Для вас", "personal", "Жанры и сходство с вашими реакциями.",
               {"genres": .40, "semantic": .34, "tfidf": .18, "source_tags": .08}),
    Definition("logic", "Подумать", "global", "В каталоге есть признаки логики, решения задач или планирования.",
               {"skills": .44, "mechanics": .20, "tfidf": .20, "genres": .12, "source_tags": .04}),
    Definition("reflex", "На реакцию", "global", "В характеристиках есть скорость, реакция или тайминг.",
               {"pace_mood": .34, "source_tags": .28, "semantic": .18, "tfidf": .12, "skills": .08}),
    Definition("bridge", "Знакомое в новом жанре", "personal", "Игры за пределами знакомых жанров. При наличии реакций учитывается сходство.",
               {"mechanics": .38, "skills": .12, "semantic": .26, "tfidf": .20, "source_tags": .04}),
    Definition("calm", "Расслабиться", "global", "У игр есть признаки спокойного или размеренного темпа.",
               {"pace_mood": .52, "spaces": .14, "tfidf": .22, "semantic": .12}),
    Definition("today", "Сегодня", "session", "Выбранное намерение и реакции текущей сессии.",
               {"motivation": .24, "pace_mood": .22, "actions": .14, "tfidf": .26, "genres": .14}),
)


class ProductCarouselFallback:
    """Separate eligibility and weights for each feed, using existing engine signals."""

    algorithm_version = "product-carousel-fallback-v1"

    def __init__(self, engine, catalog, evidence):
        self.engine = engine
        self.catalog = catalog
        self.evidence = evidence
        self.logic = self.topic("skills", "logic") | self.topic("skills", "planning")
        self.reflex = self.topic("skills", "reaction") | self.topic("mechanics", "timing")
        self.reflex.update(self.topic("mood", "dynamic"))
        block = engine.blocks["pace_mood"]
        columns = [i for i, name in enumerate(block.names) if name in {"paces.deliberate", "mood.calm"}]
        self.calm = set(np.flatnonzero(np.asarray(block.matrix[:, columns].sum(axis=1)).ravel()))
        for game_id, row in evidence.items():
            index = engine.positions[game_id]
            tags = {item["tag_id"] for item in row["aspects"] if item["score"] > 0}
            if tags & {"skills.logic", "skills.planning", "mechanics.matching"}:
                self.logic.add(index)
            if tags & {"skills.timing", "paces.fast", "mood.dynamic"}:
                self.reflex.add(index)
            if tags & {"paces.deliberate", "mood.calm"}:
                self.calm.add(index)

    def topic(self, field, key):
        return set(self.engine.topics[field].get(key, ()))

    def duration(self, index):
        game_id = self.engine.game_ids[index]
        duration = self.catalog.games[game_id].session_minutes
        properties = self.evidence.get(game_id, {}).get("session_properties", {})
        if (duration is None and properties.get("source_kind") in {"manual", "telemetry"}
                and properties.get("round_minutes") is not None):
            duration = properties["round_minutes"]
            if properties.get("startup_minutes") is not None:
                duration += properties["startup_minutes"]
        return duration

    def eligible(self, key, pool, preferred, context):
        if key == "logic":
            return pool & self.logic, {}
        if key == "reflex":
            return pool & self.reflex, {}
        if key == "calm":
            return pool & self.calm, {}
        if key == "bridge":
            return {i for i in pool if not self.engine.genres[i] & preferred}, {}
        if key != "today":
            return pool, {}
        if not any(context.values()):
            return set(), {}

        signals = {}
        for field in ("goal", "mood"):
            value = context.get(field)
            if value:
                signals[field] = (TOPICS[field][value].title, self.topic(field, value))
        theme = context.get("theme")
        if theme:
            signals["theme"] = (theme, {i for i in pool if theme in self.engine.genres[i]})
        selected = pool.intersection(set().union(*(items for _, items in signals.values()))) if signals else pool
        if theme:
            selected &= signals["theme"][1]
        budget = context.get("time_minutes")
        if budget:
            known = {i: self.duration(i) for i in selected}
            selected = {i for i in selected if known[i] is None or known[i] <= budget}
            signals["time"] = ("Указанная длительность в пределах времени",
                               {i for i in selected if known[i] is not None})
        return selected, signals

    def rank(self, profile, session, excluded_ids, context=None, stats=None, limit_rows=5, limit_items=5):
        engine = self.engine
        context = context or {}
        profile_reactions = engine._reactions(profile)
        local_reactions = engine._reactions(session or {})
        preferred = set(profile["genres"])
        anchor = preferred.union(*(engine.genres[i] for i in profile_reactions[0]))
        excluded = engine._positions(excluded_ids).union(*profile_reactions, *local_reactions)
        pool = set(range(len(engine.game_ids))) - excluded
        rows = []
        for definition in FALLBACK_DEFINITIONS:
            candidates, filters = self.eligible(definition.feed_id, pool, anchor, context)
            if not candidates:
                continue
            weights = {
                name: weight for name, weight in definition.weights.items() if engine.blocks[name].known.any()
            }
            if "semantic" not in weights:
                weights["tfidf"] = weights.get("tfidf", 0) + definition.weights.get("semantic", 0)
            total_weight = sum(weights.values())
            weights = {name: weight / total_weight for name, weight in weights.items() if weight}
            totals = np.zeros(len(engine.game_ids))
            components = []
            for key, label, block, vector in engine._weighted_signals(
                preferred, profile_reactions, local_reactions if any(local_reactions) else None, weights
            ):
                if vector.any():
                    values = block.matrix @ vector
                    totals += values
                    components.append((key, label, values, block, vector))
            for field, (label, matches) in filters.items():
                values = np.zeros(len(engine.game_ids))
                values[sorted(matches)] = engine.config["query_weight"]
                totals += values
                components.append((f"filter.{field}", label, values, None, None))
            indexes = sorted(candidates, key=lambda i: (-totals[i], i))
            top = indexes[:min(3, len(indexes))]
            relevance = float(totals[top].mean())
            # Three observed candidates form the row signal. A small coverage prior breaks
            # otherwise neutral cold-start ties; an explicit session brings its own row up.
            coverage = .012 * min(len(indexes), 5)
            intent = .65 if definition.scope == "session" else 0
            prior = .10 if definition.feed_id == "for-you" else 0
            reasons = [definition.objective]
            if definition.feed_id == "bridge" and not anchor:
                reasons = ["Подборка для первого знакомства с жанрами каталога."]
            rows.append((relevance + coverage + intent + prior, definition, indexes, totals, components, reasons))

        rows.sort(key=lambda result: -result[0])
        repeated = Counter()
        output = []
        for score, definition, indexes, totals, components, reasons in rows:
            # At large limits use the full decision pool for card continuation and research.
            if limit_items <= 6:
                unused = [i for i in indexes if repeated[i] < 2][:limit_items]
                # Preserve narrower topics when all their candidates have already appeared twice.
                indexes = unused or indexes[:1]
            indexes = indexes[:limit_items]
            repeated.update(indexes)
            output.append({
                "feed_id": definition.feed_id, "version": "fallback-1", "title": definition.title,
                "scope": definition.scope, "objective": definition.objective, "score": score,
                "reasons": reasons, "items": [engine._result(i, totals[i], components, True) for i in indexes],
                "diagnostics": {"candidate_count": len(set(indexes)) if limit_items > 6 else None},
            })
        return output[:limit_rows]


RELEASE_DEFINITIONS = Path(__file__).with_name("release_carousels.json")
RELEASE_ALGORITHM_VERSION = "carousel-ranker-v1+stage7-1"


class ShelfRanker:
    def __init__(self, modes, evidence, *, verified_catalog=False):
        self.modes = modes
        self.evidence = evidence
        if find_spec("src.recommender.carousels") is not None:
            from src.recommender.carousels import CarouselRanker, load_definitions

            definitions = None
            if verified_catalog:
                definitions = (*load_definitions(), *load_definitions(RELEASE_DEFINITIONS))
            self.ranker = CarouselRanker(modes.engine, definitions=definitions, game_evidence=evidence)
        elif verified_catalog:
            raise RuntimeError("Для проверенного снимка нужен CarouselRanker")
        else:
            self.ranker = ProductCarouselFallback(modes.engine, modes.catalog, evidence)
        self.algorithm_version = (RELEASE_ALGORITHM_VERSION if verified_catalog
                                  else getattr(self.ranker, "algorithm_version", "carousel-ranker-v1"))

    @lru_cache(maxsize=32)
    def genre_ranker(self, theme, apply_context):
        # Agent B's theme values denote topics. A product genre is an eligibility rule.
        definitions = []
        for definition in self.ranker.definitions:
            if definition.feed_id == "today":
                filters = {**definition.filters, "genres": [theme], "require_context": apply_context}
                definitions.append(replace(definition, filters=filters))
            else:
                definitions.append(definition)
        return type(self.ranker)(self.modes.engine, definitions=definitions, game_evidence=self.evidence)

    def inputs(self, context):
        values = context.model_dump(exclude_none=True)
        if context.theme in self.modes.catalog.genres and hasattr(self.ranker, "rank_feed"):
            theme = values.pop("theme")
            return self.genre_ranker(theme, bool(values)), values
        return self.ranker, values

    def rank(self, profile, session, excluded, context, *, limit_rows=5, limit_items=5):
        ranker, values = self.inputs(context)
        return ranker.rank(profile, session, excluded, context=values, stats=None,
                           limit_rows=limit_rows, limit_items=limit_items)

    def rank_feed(self, feed_id, version, profile, session, excluded, context, *, limit_items):
        ranker, values = self.inputs(context)
        if hasattr(ranker, "rank_feed"):
            return ranker.rank_feed(feed_id, profile, session, excluded, context=values, stats=None,
                                    limit_items=limit_items, version=version)
        rows = ranker.rank(profile, session, excluded, context=values, limit_rows=6, limit_items=limit_items)
        return next((row for row in rows if row["feed_id"] == feed_id and row["version"] == version), None)

    @property
    def editorial_order(self):
        return {row.feed_id: position for position, row in enumerate(
            getattr(self.ranker, "definitions", FALLBACK_DEFINITIONS)
        )}
