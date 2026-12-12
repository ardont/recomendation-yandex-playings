"""Opt-in multi-objective selection using the existing relevance gate and committee."""

from dataclasses import dataclass
from itertools import combinations
from math import isclose, isfinite
from statistics import mean, median, pstdev

from .exploration import Explorer


OBJECTIVES = ("relevance", "diversity", "uncertainty")


@dataclass(frozen=True)
class AdaptiveParameters:
    weights: tuple[float, float, float]
    early_reactions: int
    shown_diversity_threshold: float
    uncertainty_threshold: float
    phase_boost: float

    def __post_init__(self):
        controls = (self.shown_diversity_threshold, self.uncertainty_threshold, self.phase_boost)
        if (len(self.weights) != len(OBJECTIVES)
            or any(not isfinite(weight) or weight < 0 for weight in self.weights)
            or not isclose(sum(self.weights), 1.0)
            or any(not 0 <= value <= 1 for value in controls)
            or self.early_reactions < 0):
            raise ValueError("Ожидаются три неотрицательных веса с суммой 1 и корректные пороги")

    def for_state(self, reactions, shown_diversity, profile_uncertainty):
        if reactions <= self.early_reactions and shown_diversity < self.shown_diversity_threshold:
            phase = "diversity"
        elif reactions > self.early_reactions and profile_uncertainty >= self.uncertainty_threshold:
            phase = "uncertainty"
        else:
            phase = "relevance"
        return phase, tuple(
            (1 - self.phase_boost) * value + (self.phase_boost if objective == phase else 0)
            for objective, value in zip(OBJECTIVES, self.weights, strict=True)
        )


@dataclass(frozen=True)
class AdaptiveChoice:
    game_id: str
    score: float
    relevance_floor: float
    gated_candidates: int
    phase: str
    objectives: dict[str, float]
    weights: dict[str, float]
    shown_diversity: float
    profile_uncertainty: float
    committee: dict[str, float]


class ObjectiveExplorer(Explorer):
    """Rank eligible queries by a fixed mixture or feedback-dependent phase."""

    def __init__(self, engine, measures, parameters, *, adaptive=True, floor_ratio=0.30):
        super().__init__(engine, measures, floor_ratio=floor_ratio)
        self.parameters = parameters
        self.adaptive = adaptive

    def choose(self, profile, candidates, shown):
        reactions = (set(profile.get("likes", ())) | set(profile.get("dislikes", ()))) & self.all_ids
        shown_ids = (set(shown) | reactions) & self.all_ids
        possible = (set(candidates) & self.all_ids) - shown_ids
        if not possible:
            return None
        ranked = self.engine.rank(profile, self.all_ids - possible, limit=len(possible))
        if not ranked or ranked[0]["score"] < 0:
            return None

        best = ranked[0]["score"]
        floor = self.floor_ratio * best
        eligible = [row for row in ranked if row["score"] >= floor]
        history = [game_id for game_id in self.engine.game_ids if game_id in shown_ids]
        distances = [
            distance for left, right in combinations(history, 2)
            if (distance := self.measures.distance(left, right)) is not None
        ]
        shown_diversity = mean(distances) if distances else 0.0
        votes = self._committee(profile, eligible)
        uncertainty = {
            game_id: pstdev(margins.values()) for game_id, margins in votes.items() if len(margins) >= 2
        }
        profile_uncertainty = median(uncertainty.values()) if uncertainty else 0.0

        if self.adaptive:
            phase, weights = self.parameters.for_state(len(reactions), shown_diversity, profile_uncertainty)
        else:
            phase, weights = "static", self.parameters.weights
        components = {}
        for row in eligible:
            game_id = row["game_id"]
            components[game_id] = (
                row["score"] / best if best else 0.0,
                self.measures.novelty(game_id, history),
                uncertainty.get(game_id, 0.0),
            )
        selected = max(eligible, key=lambda row: sum(
            weight * component for weight, component in zip(weights, components[row["game_id"]], strict=True)
        ))
        game_id = selected["game_id"]
        return AdaptiveChoice(
            game_id, selected["score"], floor, len(eligible), phase,
            dict(zip(OBJECTIVES, components[game_id], strict=True)),
            dict(zip(OBJECTIVES, weights, strict=True)),
            shown_diversity, profile_uncertainty, votes[game_id],
        )
