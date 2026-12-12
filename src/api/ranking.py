from dataclasses import dataclass
from typing import Literal, TypedDict

from pydantic import BaseModel

Reaction = Literal["like", "dislike"]


class Profile(TypedDict):
    genres: list[str]
    likes: list[str]
    dislikes: list[str]


class RankedGame(TypedDict):
    game_id: str
    score: float
    reasons: list[str]
    blocks: dict[str, float]
    genres: dict[str, float]
    tags: dict[str, float]


class Influence(BaseModel):
    label: str
    direction: Literal["up", "down"]


class ReactionChange(BaseModel):
    title: str
    reaction: Reaction
    scope: Literal["profile", "session"]
    position_before: int
    position_after: int
    signals: list[Influence]


class Explanation(BaseModel):
    reasons: list[str]
    interests: list[Influence]
    mechanics: list[Influence]
    change: ReactionChange | None = None


@dataclass(frozen=True)
class RecentFeedback:
    game_id: str
    reaction: Reaction
    temporary: bool

    def previous_profile(self, profile: Profile) -> Profile:
        key = "likes" if self.reaction == "like" else "dislikes"
        previous = profile.copy()
        previous[key] = [game_id for game_id in previous[key] if game_id != self.game_id]
        return previous


def influences(values: dict[str, float], labels: dict[str, str], limit: int = 3) -> list[Influence]:
    ordered = sorted(values, key=lambda key: abs(values[key]), reverse=True)
    return [
        Influence(label=labels.get(key, key), direction="up" if values[key] > 0 else "down")
        for key in ordered[:limit]
        if abs(values[key]) > 1e-8
    ]


BLOCK_NAMES = {"text": "Описание", "genres": "Жанры", "taxonomy": "Игровые характеристики"}
POSITIVE_BLOCK_REASONS = {
    "text": "Описание похоже на игры, которые вы оценивали.",
    "genres": "Жанры совпали с вашими интересами.",
    "taxonomy": "Игровые характеристики совпали с вашими интересами.",
}
