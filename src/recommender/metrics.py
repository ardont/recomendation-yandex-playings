"""Relevance, diversity and observed-characteristic metrics for ranked games."""

from itertools import combinations
from math import log2
from statistics import mean

import numpy as np


K = 5
DIVERSITY_BLOCKS = (
    "genres", "source_tags", "semantic", "mechanics", "skills", "motivation",
    "spaces", "events", "pace_mood", "sessions", "actions",
)


class CatalogMeasures:
    def __init__(self, engine, catalog, features):
        self.positions = engine.positions
        self.blocks = [engine.blocks[name] for name in DIVERSITY_BLOCKS if engine.blocks[name].known.any()]
        self.genres = {game["game_id"]: set(game.get("genres") or ()) for game in catalog}
        self.characteristics = {
            row["game_id"]: {
                key for key, value in (row.get("scores") or {}).items()
                if isinstance(value, (float, int)) and not isinstance(value, bool)
                and np.isfinite(value) and value > 0
            } - set(row.get("unknowns") or ())
            for row in features
        }
        self._distances = {}

    def distance(self, left, right):
        a, b = sorted((self.positions[left], self.positions[right]))
        pair = (a, b)
        if pair not in self._distances:
            samples = []
            for block in self.blocks:
                if block.known[a] and block.known[b]:
                    matrix = block.matrix
                    if isinstance(matrix, np.ndarray):
                        cosine = float(matrix[a] @ matrix[b])
                    else:
                        cosine = float(matrix.getrow(a).multiply(matrix.getrow(b)).sum())
                    samples.append(1 - float(np.clip(cosine, 0, 1)))
            self._distances[pair] = mean(samples) if samples else None
        return self._distances[pair]

    def novelty(self, game_id, shown):
        values = [distance for seen in shown if (distance := self.distance(game_id, seen)) is not None]
        return min(values) if values else 0.0

    def metrics(self, ranking, candidates, relevance, reference_genres, seen, k=K):
        top = ranking[:k]
        grades = [relevance.get(game_id, 0) for game_id in top]
        ideal_grades = sorted((relevance.get(game_id, 0) for game_id in candidates), reverse=True)
        relevant = [game_id for game_id, grade in zip(top, grades, strict=True) if grade > 0]
        reference = set(reference_genres)
        cross_genre = [game_id for game_id in relevant if reference and self.genres[game_id]
                       and reference.isdisjoint(self.genres[game_id])]
        ideal_dcg = _dcg(ideal_grades[:k])
        first = next((i for i, game_id in enumerate(ranking, 1) if relevance.get(game_id, 0) > 0), None)
        samples = [distance for a, b in combinations(top, 2)
                   if (distance := self.distance(a, b)) is not None]
        available = set().union(*(self.characteristics.get(game_id, ()) for game_id in top))
        previously_seen = set().union(*(self.characteristics.get(game_id, ()) for game_id in seen))
        known_count = len(available & previously_seen)
        positive_count = sum(grade > 0 for grade in ideal_grades)
        return {
            "precision_at_5": len(relevant) / k,
            "ndcg_at_5": _dcg(grades) / ideal_dcg if ideal_dcg else 0.0,
            "recall_at_5": len(relevant) / positive_count if positive_count else 0.0,
            "mrr": 1 / first if first else 0.0,
            "intra_list_diversity": mean(samples) if samples else None,
            "diversity_observed_pairs": len(samples),
            "relevant_cross_genre": len(cross_genre),
            "known_characteristics": known_count,
            "new_characteristics": len(available) - known_count,
            "known_characteristics_share": known_count / len(available) if available else None,
            "new_characteristics_share": (len(available) - known_count) / len(available) if available else None,
            "top_5": top,
            "relevant_ids": relevant,
            "cross_genre_ids": cross_genre,
        }


def _dcg(grades):
    return sum((2 ** grade - 1) / log2(rank + 1) for rank, grade in enumerate(grades, 1))
