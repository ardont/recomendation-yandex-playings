import json
from pathlib import Path
from typing import Protocol, TypedDict


class Profile(TypedDict):
    genres: list[str]
    likes: list[str]
    dislikes: list[str]


class RankedGame(TypedDict):
    game_id: str
    score: float
    reasons: list[str]


class Ranker(Protocol):
    def rank(
        self, profile: Profile, excluded_ids: set[str], limit: int = 5
    ) -> list[RankedGame]: ...


class GenreStub:
    def __init__(self, catalog: list[dict], features: list[dict] | None = None):
        """Temporary engine for the shared contract. It uses catalog genres."""
        self.genres = {row["game_id"]: set(row["genres"]) for row in catalog}

    def rank(
        self, profile: Profile, excluded_ids: set[str], limit: int = 5
    ) -> list[RankedGame]:
        preferred = set(profile["genres"])
        liked = [self.genres[game_id] for game_id in profile["likes"] if game_id in self.genres]
        disliked = [
            self.genres[game_id] for game_id in profile["dislikes"] if game_id in self.genres
        ]
        cold_start = not (preferred or liked or disliked or excluded_ids)
        ranked: list[RankedGame] = []
        for game_id, genres in self.genres.items():
            if game_id in excluded_ids:
                continue
            contributions = (
                ("Выбранные жанры", 2.0 * len(genres & preferred)),
                ("Общие жанры с лайками", mean_overlap(genres, liked)),
                ("Общие жанры с дизлайками", -0.75 * mean_overlap(genres, disliked)),
                ("Разнообразный старт по числу жанров", float(len(genres)) if cold_start else 0.0),
            )
            reasons = [f"{label} {value:+.2f}" for label, value in contributions if value]
            ranked.append(
                {
                    "game_id": game_id,
                    "score": sum(value for _, value in contributions),
                    "reasons": reasons or ["Фиксированный порядок при равном счёте"],
                }
            )
        return sorted(ranked, key=lambda row: row["score"], reverse=True)[:limit]


def mean_overlap(genres: set[str], examples: list[set[str]]) -> float:
    if not examples:
        return 0.0
    return sum(len(genres & example) for example in examples) / len(examples)


def build_ranker(engine: str, catalog: list[dict], features_path: Path) -> Ranker:
    if engine == "stub":
        return GenreStub(catalog)
    if engine != "ml":
        raise ValueError("RECO_ENGINE должен быть stub или ml")

    from src.recommender.engine import RecommendationEngine

    features = None
    if features_path.is_file():
        with features_path.open(encoding="utf-8") as file:
            features = [json.loads(line) for line in file if line.strip()]
    return RecommendationEngine(catalog, features=features)
