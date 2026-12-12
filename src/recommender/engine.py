"""CPU recommender implementing the shared v0 rank contract."""

import re
from collections.abc import Iterable, Mapping, Sequence

import numpy as np
from scipy.sparse import csr_matrix
from sklearn.feature_extraction import DictVectorizer
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize


DISLIKE_WEIGHT = 0.75
GENRE_PRIOR_WEIGHT = 1.0
BLOCK_WEIGHTS = (0.65, 0.35, 0.20)


def _feature_matrix(rows: list[dict], vectorizer: DictVectorizer) -> csr_matrix:
    matrix = vectorizer.fit_transform(rows or [{}])[:len(rows)]
    matrix.eliminate_zeros()
    return normalize(matrix) if all(matrix.shape) else matrix


def _similarities(matrix, likes, dislikes, prior=None):
    profile = np.zeros(matrix.shape[1], dtype=np.float64)
    if likes:
        profile += np.asarray(matrix[likes].mean(axis=0)).ravel()
    if dislikes:
        profile -= DISLIKE_WEIGHT * np.asarray(matrix[dislikes].mean(axis=0)).ravel()
    if prior is not None:
        profile += GENRE_PRIOR_WEIGHT * prior

    norm = np.linalg.norm(profile)
    if norm <= 1e-12:
        return np.zeros(matrix.shape[0])
    return matrix @ (profile / norm)


class RecommendationEngine:
    """Rank catalog IDs using text and genre feedback, with optional taxonomy scores."""

    def __init__(
        self,
        catalog: Sequence[Mapping],
        features: Iterable[Mapping] | None = None,
    ):
        self.game_ids = [game["game_id"] for game in catalog]
        self.positions = {game_id: index for index, game_id in enumerate(self.game_ids)}
        if len(self.positions) != len(self.game_ids):
            raise ValueError("Повторяющийся game_id в каталоге")

        texts = [
            " ".join(game.get(field) or "" for field in ("title", "description", "how_to_play"))
            for game in catalog
        ]
        vectorizer = TfidfVectorizer(ngram_range=(1, 2), token_pattern=r"(?u)\b\w+\b")
        self.text = (
            vectorizer.fit_transform(texts)
            if any(re.search(r"\w", value) for value in texts)
            else csr_matrix((len(texts), 0))
        )
        self.genre_vectorizer = DictVectorizer()
        self.genres = _feature_matrix(
            [{genre: 1.0 for genre in (game.get("genres") or ())} for game in catalog],
            self.genre_vectorizer,
        )

        tag_scores = {}
        for row in features or ():
            game_id = row["game_id"]
            if game_id not in self.positions:
                continue
            if game_id in tag_scores:
                raise ValueError(f"Повторяющийся game_id в признаках: {game_id}")
            tag_scores[game_id] = {
                tag_id: float(score)
                for tag_id, score in row.get("scores", {}).items()
                if isinstance(score, (float, int)) and not isinstance(score, bool)
                and np.isfinite(score)
            }
        self.tags = _feature_matrix(
            [tag_scores.get(game_id, {}) for game_id in self.game_ids], DictVectorizer()
        )
        self.tag_coverage = self.tags.getnnz(axis=1) > 0

    def rank(self, profile, excluded_ids, limit=5):
        if limit <= 0 or not self.game_ids:
            return []

        def positions(key):
            return sorted({self.positions[item] for item in profile.get(key, ())
                           if item in self.positions})

        likes = positions("likes")
        dislikes = positions("dislikes")
        preferred_genres = self.genre_vectorizer.transform(
            [{genre: 1.0 for genre in profile.get("genres", ())}]
        ).toarray().ravel()
        norm = np.linalg.norm(preferred_genres)
        if norm:
            preferred_genres /= norm

        contributions = np.column_stack((
            _similarities(self.text, likes, dislikes),
            _similarities(self.genres, likes, dislikes, preferred_genres),
            _similarities(
                self.tags,
                [index for index in likes if self.tag_coverage[index]],
                [index for index in dislikes if self.tag_coverage[index]],
            ),
        )) * BLOCK_WEIGHTS
        totals = contributions.sum(axis=1)
        excluded = set(excluded_ids)
        candidates = [index for index, game_id in enumerate(self.game_ids) if game_id not in excluded]
        candidates.sort(key=totals.__getitem__, reverse=True)
        labels = ("Текст (TF-IDF)", "Жанры", "Таксономия")
        return [
            {
                "game_id": self.game_ids[index],
                "score": float(totals[index]),
                "reasons": [
                    f"{label} {value:+.3f}"
                    for label, value in zip(labels, contributions[index], strict=True)
                    if abs(value) > 1e-10
                ] or ["Фиксированный порядок при равном счёте"],
            }
            for index in candidates[:limit]
        ]
