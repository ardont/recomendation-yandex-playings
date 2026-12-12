from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.recommender.engine import RecommendationEngine
from src.recommender.modes import MODE_FIELDS, PRIMARY_FILTER
from src.recommender.product import ProductModes

from .artifacts import Artifacts
from .catalog import Catalog, NonEmpty
from .ranking import (
    POSITIVE_BLOCK_REASONS,
    Explanation,
    Profile,
    RankedGame,
    ReactionChange,
    RecentFeedback,
    influences,
)

ModeKind = Literal["general", "mechanics", "skills", "spaces", "context", "explore"]


class ModeSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ModeKind = "general"
    filters: dict[NonEmpty, NonEmpty] = Field(default_factory=dict)
    time_minutes: Literal[5, 15, 30] | None = None

    @property
    def temporary(self) -> bool:
        return self.kind != "general" or self.time_minutes is not None

    @property
    def theme(self) -> tuple[str, str | None]:
        return self.kind, self.filters.get(PRIMARY_FILTER.get(self.kind, ""))


class ModeOption(BaseModel):
    value: str
    label: str


class ModeState(BaseModel):
    selection: ModeSelection
    options: dict[str, list[ModeOption]]


def valid_mode(selection: ModeSelection, options: dict[str, list[ModeOption]]) -> bool:
    primary = PRIMARY_FILTER.get(selection.kind)
    if primary and primary not in selection.filters:
        return False
    if selection.kind == "context" and not (selection.filters or selection.time_minutes):
        return False
    return all(
        field in MODE_FIELDS[selection.kind] and any(option.value == value for option in options[field])
        for field, value in selection.filters.items()
    )


class ModeRecommender:
    def __init__(self, catalog: Catalog, artifacts: Artifacts, source_tags: dict[str, str] | None = None):
        self.catalog = catalog
        self.artifacts = artifacts
        self.engine = RecommendationEngine(catalog.rows, artifacts.engine_rows(), source_tags=source_tags)
        self.adapter = ProductModes(self.engine, ModeOption)
        tags = artifacts.tags
        self.unknown = {
            row.game_id: [tag.label for tag in tags.values() if tag.id not in row.scores or tag.id in row.unknowns]
            for row in artifacts.rows if row.taxonomy_version
        }

    def options(self, preferred_genres: list[str], shown: set[str], selection: ModeSelection):
        return self.adapter.options(preferred_genres, shown, selection)

    def rank(
        self,
        selection: ModeSelection,
        profile: Profile,
        session: Profile,
        excluded: set[str],
        *,
        include_taxonomy: bool = True,
    ) -> list[RankedGame]:
        budget = selection.time_minutes
        durations = {
            game_id: game.session_minutes
            for game_id, game in self.catalog.games.items()
            if game.session_minutes is not None
        }
        ranked = self.engine.rank_details(
            profile, excluded, limit=len(self.catalog.games),
            mode=selection.kind, filters=selection.filters,
            session=session if selection.temporary else None, include_taxonomy=include_taxonomy,
        )
        if budget:
            over_budget = {game_id for game_id, duration in durations.items() if duration > budget}
            ranked = [item for item in ranked if item["game_id"] not in over_budget]
            ranked.sort(key=lambda item: item["game_id"] in durations, reverse=True)
        if not (selection.temporary or excluded or any(profile.values())):
            ranked.sort(key=lambda item: len(self.catalog.games[item["game_id"]].genres), reverse=True)
        return ranked

    def recommend(
        self,
        selection: ModeSelection,
        profile: Profile,
        session: Profile,
        excluded: set[str],
        feedback: RecentFeedback | None,
    ) -> tuple[str, Explanation] | None:
        ranked = self.rank(selection, profile, session, excluded)
        if not ranked:
            return None
        chosen = ranked[0]
        game_id = chosen["game_id"]
        contributions = chosen["contributions"]
        reasons = []
        if selection.time_minutes and self.catalog.games[game_id].session_minutes is not None:
            reasons.append("Указанная длительность укладывается в выбранное время.")
        for part in sorted(contributions, key=lambda part: -part["value"]):
            if part["value"] <= 0:
                continue
            key = part["block"].removeprefix("session.")
            if key == "filter.genre":
                reason = "Игра из выбранного нового жанра."
            elif key.startswith("filter."):
                reason = f"Подходит по выбору «{part['label']}»."
            elif key in POSITIVE_BLOCK_REASONS:
                reason = POSITIVE_BLOCK_REASONS[key]
            elif part["feature"]:
                reason = f"Учтена характеристика «{part['feature']['title']}»."
            else:
                continue
            if reason not in reasons:
                reasons.append(reason)
        if not reasons:
            if contributions:
                reasons.append("В порядке показа учтены ваши реакции.")
            elif not (selection.temporary or excluded or any(profile.values())) and len(
                self.catalog.games[game_id].genres
            ) > 1:
                reasons.append("Подбор начинается с игры нескольких жанров.")
            else:
                reasons.append("При равном приоритете действует порядок каталога.")
        change = self.change(selection, profile, session, excluded, chosen, feedback) if feedback else None
        return game_id, Explanation(
            reasons=reasons[:3],
            interests=self.features(chosen, "genres"),
            mechanics=self.features(chosen, "mechanics"),
            change=change,
        )

    @staticmethod
    def features(row: RankedGame, block: str):
        values: dict[str, float] = {}
        for part in row["contributions"]:
            feature = part["feature"]
            if part["block"].removeprefix("session.") == block and feature:
                title = feature["title"]
                values[title] = values.get(title, 0) + feature["value"]
        return influences(values, {})

    def change(
        self, selection: ModeSelection, profile: Profile, session: Profile, excluded: set[str],
        chosen: RankedGame, feedback: RecentFeedback,
    ) -> ReactionChange:
        base_profile, base_session = feedback.without_reaction(profile, session)
        previous = self.rank(selection, base_profile, base_session, excluded)
        position, prior = next(
            (index, item) for index, item in enumerate(previous, 1) if item["game_id"] == chosen["game_id"]
        )
        changes = {part["label"]: -part["value"] for part in prior["contributions"]}
        for part in chosen["contributions"]:
            label = part["label"]
            changes[label] = changes.get(label, 0) + part["value"]
        return ReactionChange(
            title=self.catalog.games[feedback.game_id].title, reaction=feedback.reaction,
            scope="session" if feedback.temporary else "profile",
            position_before=position, position_after=1, signals=influences(changes, {}),
        )
