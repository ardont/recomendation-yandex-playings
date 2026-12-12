"""Optional relevance-gated query selection over the existing recommender."""

from dataclasses import dataclass

import numpy as np


STRATEGIES = ("exploitation", "random", "diversity", "uncertainty", "hybrid")
HYPOTHESES = {
    "genres": ("genres",),
    "source_tags": ("source_tags",),
    "control": ("mechanics", "actions"),
    "skills": ("skills",),
    "goals_events": ("motivation", "events"),
    "setting": ("spaces",),
    "pace_sessions": ("pace_mood", "sessions"),
    "semantics": ("semantic",),
}


@dataclass(frozen=True)
class Selection:
    game_id: str
    score: float
    mode_value: float | None
    relevance_floor: float
    gated_candidates: int
    committee: dict[str, float] | None = None


class Explorer:
    """Select one game with the same eligibility rule for all exploration strategies."""

    def __init__(self, engine, measures, *, seed=None, floor_ratio=0.30, hybrid_relevance=0.70):
        if not 0 <= floor_ratio <= 1 or not 0 <= hybrid_relevance <= 1:
            raise ValueError("Настройки exploration должны быть в диапазоне [0, 1]")
        self.engine = engine
        self.measures = measures
        self.rng = np.random.default_rng(seed)
        self.floor_ratio = floor_ratio
        self.hybrid_relevance = hybrid_relevance
        self.all_ids = set(engine.game_ids)

    def _committee(self, profile, eligible):
        engine = self.engine
        indices = [engine.positions[row["game_id"]] for row in eligible]
        votes = {row["game_id"]: {} for row in eligible}
        reactions = engine._reactions(profile)
        preferred = set(profile.get("genres", ()))
        prior = np.asarray([name in preferred for name in engine.blocks["genres"].names], dtype=float)
        if prior.any():
            prior /= np.linalg.norm(prior)
        for hypothesis, members in HYPOTHESES.items():
            counts = np.zeros(len(indices), dtype=int)
            totals = np.zeros(len(indices))
            for name in members:
                block = engine.blocks[name]
                known = block.known[indices]
                if not known.any():
                    continue
                signal = engine._signal(block, reactions, prior if name == "genres" else None)
                norm = np.linalg.norm(signal)
                if norm <= 1e-12:
                    continue
                scores = np.asarray(block.matrix[indices] @ (signal / norm)).ravel()
                totals[known] += np.clip(scores[known], -1.0, 1.0)
                counts += known
            for row, total, count in zip(eligible, totals, counts, strict=True):
                if count:
                    votes[row["game_id"]][hypothesis] = float(total / count)
        return votes

    def choose(self, profile, candidates, shown, strategy):
        if strategy not in STRATEGIES:
            raise ValueError(f"Неизвестная стратегия: {strategy}")
        shown_ids = set(shown)
        seen = shown_ids | set(profile.get("likes", ())) | set(profile.get("dislikes", ()))
        possible = (self.all_ids & set(candidates)) - seen
        if not possible:
            return None
        ranked = self.engine.rank(profile, self.all_ids - possible, limit=len(possible))
        if not ranked or ranked[0]["score"] < 0:
            return None
        best = ranked[0]["score"]
        floor = self.floor_ratio * best
        eligible = [row for row in ranked if row["score"] >= floor]
        committee = None
        value = None
        if strategy == "random":
            selected = eligible[int(self.rng.integers(len(eligible)))]
        elif strategy == "diversity":
            anchors = [game_id for game_id in self.engine.game_ids if game_id in seen]
            selected = max(eligible, key=lambda row: self.measures.novelty(row["game_id"], anchors))
            value = self.measures.novelty(selected["game_id"], anchors)
        elif strategy in ("uncertainty", "hybrid"):
            votes = self._committee(profile, eligible)
            disagreement = {
                game_id: float(np.std(list(margins.values()))) if len(margins) >= 2 else None
                for game_id, margins in votes.items()
            }

            def priority(row):
                uncertainty = disagreement[row["game_id"]] or 0.0
                if strategy == "uncertainty":
                    return uncertainty
                relevance = row["score"] / best if best else 1.0
                return self.hybrid_relevance * relevance + (1 - self.hybrid_relevance) * uncertainty

            selected = max(eligible, key=priority)
            value = disagreement[selected["game_id"]]
            committee = votes[selected["game_id"]]
        else:
            selected = eligible[0]
        return Selection(selected["game_id"], selected["score"], value, floor, len(eligible), committee)
