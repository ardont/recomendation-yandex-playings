"""Opt-in research policies restricted to independently eligible carousel items."""

from dataclasses import replace

from .adaptive_exploration import AdaptiveParameters, ObjectiveExplorer
from .carousels import CarouselRanker, _reasons, load_definitions
from .exploration import Explorer
from .metrics import CatalogMeasures


STRATEGIES = ("diversity", "uncertainty", "adaptive")
EXPLORATION_FEEDS = ("familiar-mechanics", "surprise")
STAGE5_PARAMETERS = AdaptiveParameters((.25, .25, .50), 3, .50, .22, .40)


def exploration_definitions(strategy, feed_ids=EXPLORATION_FEEDS):
    """Make an explicit variant whose changed rows get separate statistics."""
    definitions = load_definitions()
    targets = set(feed_ids)
    if strategy not in STRATEGIES or not targets.issubset(EXPLORATION_FEEDS):
        raise ValueError("Неизвестная политика или лента без разрешения на exploration")
    return tuple(
        replace(feed, strategy=strategy, version=f"{feed.version}-{strategy}")
        if feed.feed_id in targets else feed for feed in definitions
    )


class _CarouselScores:
    """Give the Stage 4/5 selectors the local objective instead of the general ranking."""

    def __init__(self, engine, items):
        self.engine = engine
        self.items = items

    def __getattr__(self, name):
        return getattr(self.engine, name)

    def rank(self, profile, excluded, limit):
        return [row for row in self.items if row["game_id"] not in excluded][:limit]


class ExplorationCarouselRanker(CarouselRanker):
    def __init__(self, engine, definitions=None, game_evidence=None):
        super().__init__(engine, definitions, game_evidence)
        if any(feed.strategy not in ("relevance", *STRATEGIES) for feed in self.definitions):
            raise ValueError("Неизвестная политика exploration")
        catalog = [{"game_id": game_id, "genres": genres}
                   for game_id, genres in zip(engine.game_ids, engine.genres, strict=True)]
        self.measures = CatalogMeasures(engine, catalog, ())

    def _apply_strategy(self, feed, request, items):
        if feed.strategy == "relevance" or len(items) < 2 or items[0]["score"] <= 0 or not request.history:
            return items
        ids = self.engine.game_ids
        profile_key = "session" if feed.scope == "session" else "long"
        likes, dislikes = request.reactions[profile_key]
        profile = {"genres": sorted(request.anchor_genres) if profile_key == "long" else (),
                   "likes": [ids[i] for i in sorted(likes)], "dislikes": [ids[i] for i in sorted(dislikes)]}
        shown = [ids[i] for i in request.history]
        candidates = [row["game_id"] for row in items]
        adapter = _CarouselScores(self.engine, items)
        if feed.strategy == "adaptive":
            choice = ObjectiveExplorer(adapter, self.measures, STAGE5_PARAMETERS).choose(profile, candidates, shown)
        else:
            choice = Explorer(adapter, self.measures).choose(profile, candidates, shown, feed.strategy)
        if choice is None or choice.game_id == candidates[0]:
            return items

        selected = next(row for row in items if row["game_id"] == choice.game_id)
        label = {"diversity": "Отличие от уже виденных игр",
                 "uncertainty": "Расхождение оценок характеристик",
                 "adaptive": "Адаптивный выбор исследовательской игры"}[feed.strategy]
        diagnostics = {"strategy": feed.strategy, "relevance_score": choice.score,
                       "relevance_floor": choice.relevance_floor, "eligible_count": choice.gated_candidates,
                       "local_leader": candidates[0], "local_leader_score": items[0]["score"]}
        if feed.strategy == "adaptive":
            diagnostics.update(phase=choice.phase, objectives=choice.objectives, weights=choice.weights,
                               shown_diversity=choice.shown_diversity, profile_uncertainty=choice.profile_uncertainty)
        else:
            diagnostics["criterion"] = choice.mode_value
        if choice.committee:
            diagnostics["committee"] = choice.committee

        # A single bonus can move a close contender, while preserving large relevance gaps.
        bonus = min(.18, items[0]["score"] - choice.score + .015)
        parts = [*selected["contributions"], {"block": "exploration", "label": label,
                                             "value": bonus, "feature": None}]
        return [dict(row, score=row["score"] + bonus, contributions=parts, reasons=_reasons(parts, ""),
                     diagnostics={**row["diagnostics"], "exploration": diagnostics})
                if row is selected else row for row in items]
