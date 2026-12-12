from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel
from typing_extensions import TypedDict

Reaction = Literal["like", "dislike"]


class Profile(TypedDict):
    genres: list[str]
    likes: list[str]
    dislikes: list[str]


class FeatureInfluence(TypedDict):
    id: str
    title: str
    value: float


class Contribution(TypedDict):
    block: str
    label: str
    value: float
    feature: FeatureInfluence | None


class RankedGame(TypedDict):
    game_id: str
    score: float
    reasons: list[str]
    contributions: list[Contribution]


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

    def without_reaction(self, profile: Profile, session: Profile) -> tuple[Profile, Profile]:
        key = "likes" if self.reaction == "like" else "dislikes"
        previous = (session if self.temporary else profile).copy()
        previous[key] = [game_id for game_id in previous[key] if game_id != self.game_id]
        return (profile, previous) if self.temporary else (previous, session)


def influences(values: dict[str, float], labels: dict[str, str], limit: int = 3) -> list[Influence]:
    ordered = sorted(values, key=lambda key: abs(values[key]), reverse=True)
    return [
        Influence(label=labels.get(key, key), direction="up" if values[key] > 0 else "down")
        for key in ordered[:limit]
        if abs(values[key]) > 1e-8
    ]


POSITIVE_BLOCK_REASONS = {
    "tfidf": "Описание похоже на игры, которые вы оценивали.",
    "genres": "Жанры совпали с вашими интересами.",
    "semantic": "По смыслу игра близка к тем, которые вы оценивали.",
    "source_tags": "Исходные теги совпали с вашими интересами.",
}
