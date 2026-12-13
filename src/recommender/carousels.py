"""Independent game and carousel ranking. Public Stage 6 contract."""

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from statistics import mean

import numpy as np

from .carousel_evidence import FeedEvidence, context_values, number
from .features import BLOCK_LABELS


DEFINITIONS_PATH = Path(__file__).with_name("carousel_definitions.json")
VISIBLE = {"active", "global", "experimental"}
LOCAL = {
    "theme": "Подходит теме игры", "bridge": "Связь со знакомым опытом",
    "novelty": "Жанр вне знакомых интересов", "time_fit": "Известное время укладывается в запрос",
}
LABELS = {
    **BLOCK_LABELS, **LOCAL,
    "feedback": "Реакции на игры этой темы", "profile_fit": "Совпадение с интересами",
    "context_fit": "Соответствие текущему запросу", "candidate_quality": "Подходящие игры в подборке",
    "common_candidate_quality": "Позиции игр по общему критерию релевантности",
    "availability": "Доступные игры", "row_overlap": "Пересечение с показанными лентами",
    "duplicate": "Игра уже есть в другой ленте", "stats": "Подтверждённые выборы этой ленты",
    "anchor": "Основная персональная лента",
}
FILTERS = frozenset({"topic", "genres", "all_features", "cross_genre", "min_bridge", "require_context"})


@dataclass(frozen=True)
class FeedDefinition:
    feed_id: str
    version: str
    title: str
    scope: str
    objective: str
    filters: Mapping
    weights: Mapping[str, float]
    lifecycle: str = "active"
    strategy: str = "relevance"

    def __post_init__(self):
        names = (self.feed_id, self.version, self.title, self.objective)
        if any(not isinstance(value, str) or not value.strip() for value in names):
            raise ValueError("Ленте нужны строковые feed_id, version, title и objective")
        if (self.scope not in ("global", "personal", "session")
            or self.lifecycle not in VISIBLE | {"candidate"} or not self.strategy):
            raise ValueError(f"{self.feed_id}: неверная область, жизненный цикл или стратегия")
        if set(self.filters) - FILTERS:
            raise ValueError(f"{self.feed_id}: неизвестный фильтр")
        if (not self.weights or any(name not in BLOCK_LABELS and name not in LOCAL for name in self.weights)
            or any(not number(weight, 0, float("inf")) for weight in self.weights.values())
            or not any(self.weights.values())):
            raise ValueError(f"{self.feed_id}: нужны конечные неотрицательные веса известных признаков")


def load_definitions(source=None):
    if source is None or isinstance(source, (str, Path)):
        source = json.loads(Path(source or DEFINITIONS_PATH).read_text(encoding="utf-8"))
    definitions = tuple(row if isinstance(row, FeedDefinition) else FeedDefinition(**row) for row in source)
    if len({row.feed_id for row in definitions}) != len(definitions):
        raise ValueError("Загружайте только одну версию каждого feed_id")
    return definitions


@dataclass(frozen=True)
class _Signal:
    block: object
    direction: np.ndarray
    values: np.ndarray


@dataclass
class _Request:
    available: list[int]
    signals: dict
    reactions: dict
    anchor_genres: set
    distinct: np.ndarray
    bridge: np.ndarray
    contexts: tuple
    time: float | None
    history: list[int]


@dataclass
class _Feed:
    definition: FeedDefinition
    items: list[dict]
    factors: dict
    stats_used: bool


def _contributions(values):
    return [{"block": name, "label": LABELS.get(name, name), "value": float(value), "feature": feature}
            for name, value, feature in values if abs(value) > 1e-12]


def _reasons(parts, fallback):
    return [
        f"{part['label']} {part['value']:+.3f}" + (
            f" · {part['feature']['title']}" if part.get("feature") else ""
        ) for part in sorted(parts, key=lambda row: -abs(row["value"]))
    ] or [fallback]


def _row_stats(stats, definition):
    if stats is None:
        return None
    key = definition.feed_id, definition.version
    if isinstance(stats, Mapping):
        row = stats.get(key, stats.get(":".join(key)))
    else:
        row = next((row for row in stats if (row.get("feed_id"), row.get("version")) == key), None)
    if not row or row.get("synthetic") is not False or row.get("simulated", False) is not False:
        return None
    impressions, selections = row.get("impressions"), row.get("selections")
    if type(impressions) is int and type(selections) is int and impressions > 0 and 0 <= selections <= impressions:
        return .12 * selections / (impressions + 50)
    return None


class CarouselRanker:
    """Rank each row's eligible items, then choose a personalized row order."""

    def __init__(self, engine, definitions=None, game_evidence=None):
        self.engine = engine
        self.definitions = load_definitions(definitions)
        self.evidence = FeedEvidence(engine, game_evidence)
        self.blocks = {name: block for name, block in engine.blocks.items()
                       if any(feed.weights.get(name) for feed in self.definitions)}

    def _signals(self, profile):
        result = {}
        for key, _, block, vector in self.engine._weighted_signals(
            set(profile.get("genres", ())), self.engine._reactions(profile), None,
            dict.fromkeys(self.blocks, 1.0),
        ):
            if vector.any():
                result[key] = _Signal(block, vector, np.asarray(block.matrix @ vector).ravel())
        return result

    def _bridges(self, reactions, anchor_genres):
        likes, dislikes = reactions
        if not likes:
            likes = [index for index, genres in enumerate(self.engine.genres)
                     if genres & anchor_genres and index not in dislikes]
        if not likes:
            return np.zeros(len(self.engine.game_ids))
        groups = []
        for names in (("mechanics", "actions", "skills"), ("source_tags", "semantic", "tfidf")):
            best = np.zeros(len(self.engine.game_ids))
            for name in names:
                block = self.engine.blocks[name]
                vector = self.engine._signal(block, (likes, dislikes))
                norm = np.linalg.norm(vector)
                if norm:
                    best = np.maximum(best, np.asarray(block.matrix @ (vector / norm)).ravel())
            groups.append(best)
        return np.maximum(groups[0], .65 * groups[1])

    def _request(self, profile, session, excluded_ids, context):
        session = session or {}
        personal = self.engine._reactions(profile)
        local = self.engine._reactions(session)
        history = self.engine._positions(excluded_ids).union(*personal, *local)
        genres = set(profile.get("genres", ())).union(*(self.engine.genres[i] for i in personal[0]))
        distinct = np.asarray([bool(genres and item and item.isdisjoint(genres)) for item in self.engine.genres])
        topics, time = context_values(context or {})
        return _Request(
            [i for i in range(len(self.engine.game_ids)) if i not in history],
            {"long": self._signals(profile), "session": self._signals(session)},
            {"long": personal, "session": local}, genres, distinct, self._bridges(personal, genres),
            topics, time, sorted(history),
        )

    def _candidate(self, feed, request, index):
        f = feed.filters
        duration = self.evidence.timing[index]
        if f.get("genres") and not self.engine.genres[index].intersection(f["genres"]):
            return None
        if f.get("cross_genre") and (not request.distinct[index] or request.bridge[index] < f.get("min_bridge", 0)):
            return None
        topics = [f["topic"]] if f.get("topic") else []
        topics.extend(f.get("all_features", ()))
        if f.get("require_context"):
            if not request.contexts and request.time is None:
                return None
            topics.extend(request.contexts)
            if request.time is not None and (duration is None or duration > request.time):
                return None
        strengths = [self.evidence.match(index, key) for key in topics]
        if any(value <= 0 for value in strengths):
            return None
        evidence = []
        for key, strength in zip(topics, strengths, strict=True):
            feature, title = self.evidence.label(index, key)
            evidence.append({"id": feature, "title": title, "strength": strength})
        return (mean(strengths) if strengths else None), duration, evidence

    def _item(self, feed, request, index, topic, duration, topic_evidence, independent):
        local = {
            "theme": topic,
            "bridge": request.bridge[index] if feed.filters.get("cross_genre") else None,
            "novelty": (1 - request.bridge[index]) if request.distinct[index] else None,
            "time_fit": 1.0 if feed.filters.get("require_context") and request.time is not None else None,
        }
        source = "session" if feed.scope == "session" else "long"
        signals = request.signals[source]
        components, active_weight, profile_gain = [], 0.0, 0.0
        if independent:
            for name, weight in feed.weights.items():
                if not weight:
                    continue
                if name in local:
                    value, evidence = local[name], None
                    if name == "theme" and topic_evidence:
                        strongest = max(topic_evidence, key=lambda match: match["strength"])
                        evidence = {"id": strongest["id"], "title": strongest["title"],
                                    "value": strongest["strength"] / len(topic_evidence)}
                elif name in signals and signals[name].block.known[index]:
                    signal = signals[name]
                    value = float(signal.values[index])
                    evidence = signal.block.evidence(index, signal.direction)
                    profile_gain += weight * value
                else:
                    continue
                if value is not None:
                    active_weight += weight
                    components.append((name, weight * value, evidence))
        if active_weight:
            parts = _contributions((name, value / active_weight, detail) for name, value, detail in components)
            for part in parts:
                if part["feature"]:
                    part["feature"]["value"] *= feed.weights[part["block"]] / active_weight
        else:
            parts = []
        return {
            "game_id": self.engine.game_ids[index], "score": sum(part["value"] for part in parts),
            "reasons": _reasons(parts, "Порядок каталога среди подходящих игр"),
            "contributions": parts,
            "diagnostics": {
                "known_session_minutes": duration, "feature_version": self.evidence.versions[index],
                "active_weight": active_weight, "theme_evidence": topic_evidence,
            },
            "_index": index, "_profile": profile_gain / active_weight if active_weight else 0.0,
        }

    def _theme_feedback(self, feed, request):
        keys = [feed.filters["topic"]] if feed.filters.get("topic") else []
        keys.extend(feed.filters.get("all_features", ()))
        if feed.filters.get("require_context"):
            keys.extend(request.contexts)
        if not keys:
            return 0.0

        def average(indices):
            return mean(mean(self.evidence.match(index, key) for key in keys) for index in indices) if indices else 0.0

        likes, dislikes = request.reactions["session" if feed.scope == "session" else "long"]
        return average(likes) - .75 * average(dislikes)

    def _build(self, feed, request, stats, limit_items, independent=True):
        items = []
        for index in request.available:
            allowed = self._candidate(feed, request, index)
            if allowed is not None:
                items.append(self._item(feed, request, index, *allowed, independent))
        if not items:
            return None
        if independent:
            items.sort(key=lambda item: (-item["score"], item["_index"]))
        top = items[:min(3, limit_items)]
        if independent:
            items = self._apply_strategy(feed, request, items)
        measured = _row_stats(stats, feed)
        topic = feed.filters.get("topic")
        context_fit = (
            .42 if feed.filters.get("require_context") else
            .24 if topic in request.contexts else
            .12 * mean(bool(request.contexts) and all(self.evidence.match(item["_index"], key) > 0
                                                      for key in request.contexts) for item in top)
        )
        return _Feed(feed, items, {
            "anchor": .10 if feed.objective == "personal_relevance" else 0.0,
            "feedback": .26 * self._theme_feedback(feed, request),
            "profile_fit": .22 * mean(row["_profile"] for row in top),
            "context_fit": context_fit,
            "candidate_quality": .16 * mean(max(0.0, row["score"]) for row in top),
            "availability": .10 * min(1.0, len(items) / limit_items),
            "novelty": .06 * mean(bool(request.distinct[row["_index"]]) for row in top),
            "stats": measured or 0.0,
        }, measured is not None)

    def _apply_strategy(self, feed, request, items):
        # Experimental policies use a subclass. Default item rankings stay stable.
        return items

    def _allocate(self, feed, repeats, limit, *, preserve_catalog_order=False):
        candidates = [row for row in feed.items if repeats[row["game_id"]] < 2]
        if not preserve_catalog_order:
            candidates.sort(key=lambda row: -(row["score"] - .10 * repeats[row["game_id"]]))
        visible = []
        for row in candidates[:limit]:
            item = {key: value for key, value in row.items() if not key.startswith("_")}
            if repeats[row["game_id"]]:
                part = _contributions([("duplicate", -.10, None)])
                item["score"] -= .10
                item["contributions"] = item["contributions"] + part
                item["reasons"] = _reasons(item["contributions"], "")
            visible.append(item)
        return visible

    def _result(self, row, items, overlap):
        definition = row.definition
        factors = {**row.factors, "row_overlap": -.16 * overlap}
        parts = _contributions((key, value, None) for key, value in factors.items())
        return {
            "feed_id": definition.feed_id, "version": definition.version, "title": definition.title,
            "scope": definition.scope, "objective": definition.objective, "score": sum(factors.values()),
            "reasons": _reasons(parts, "Порядок конфигурации"), "items": items,
            "diagnostics": {"contributions": parts, "eligible_count": len(row.items),
                            "real_stats_used": row.stats_used, "strategy": definition.strategy},
        }

    def _first_row(self, rows, options, context, limit_items):
        return None

    def _prepare_rows(self, rows, limit_items):
        return rows

    def _rank(self, profile, session, excluded_ids, context, stats, limit_rows, limit_items,
              *, independent, personalize_rows):
        if limit_rows <= 0 or limit_items <= 0:
            return []
        request = self._request(profile, session, excluded_ids, context)
        rows = [row for feed in self.definitions if feed.lifecycle in VISIBLE
                if (row := self._build(feed, request, stats, limit_items, independent))]
        if personalize_rows:
            rows = self._prepare_rows(rows, limit_items)
        results, previous, repeats = [], [], Counter()
        while rows and len(results) < limit_rows:
            options = []
            for position, row in enumerate(rows):
                items = self._allocate(row, repeats, limit_items, preserve_catalog_order=not independent)
                if items:
                    ids = {item["game_id"] for item in items}
                    similarity = max((len(ids & past) / len(ids | past) for past in previous), default=0.0)
                    options.append((sum(row.factors.values()) - .16 * similarity, position, items, ids, similarity))
            if not options:
                break
            option = max(options, key=lambda value: (value[0], -value[1])) if personalize_rows else options[0]
            constraint = self._first_row(rows, options, context, limit_items) if not results and personalize_rows else None
            if constraint:
                option, reason = constraint
            _, position, items, ids, similarity = option
            result = self._result(rows.pop(position), items, similarity)
            if constraint:
                result["diagnostics"]["first_row_rule"] = reason
                result["reasons"].insert(0, reason)
            results.append(result)
            previous.append(ids)
            repeats.update(ids)
        return results

    def rank(self, profile, session, excluded_ids, context=None, stats=None, limit_rows=5, limit_items=5):
        return self._rank(profile, session, excluded_ids, context, stats, limit_rows, limit_items,
                          independent=True, personalize_rows=True)

    def rank_feed(self, feed_id, profile, session, excluded_ids, context=None, stats=None, limit_items=5, *, version=None):
        """Resolve an open carousel by stable ID and optional bound version."""
        feed = next((feed for feed in self.definitions if feed.feed_id == feed_id and feed.lifecycle in VISIBLE
                     and (version is None or feed.version == version)), None)
        if feed is None or limit_items <= 0:
            return None
        request = self._request(profile, session, excluded_ids, context)
        row = self._build(feed, request, stats, limit_items)
        if row:
            return self._result(row, self._allocate(row, Counter(), limit_items), 0.0)
        return None
