from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.recommender.engine import RecommendationEngine

from .artifacts import Artifacts
from .catalog import Catalog, Game, NonEmpty
from .ranking import (
    BLOCK_NAMES,
    POSITIVE_BLOCK_REASONS,
    Explanation,
    Influence,
    Profile,
    RankedGame,
    ReactionChange,
    RecentFeedback,
    influences,
)

ModeKind = Literal["general", "mechanics", "skills", "spaces", "context", "explore"]
THEMES = {"mechanics": "mechanics", "skills": "skills", "spaces": "spaces", "explore": "genre"}

# The first set contains catalog tags. The second contains the IDs from the ML taxonomy.
TOPICS = {
    "mechanics": {
        "timing": ("Тайминг", {"тайминг"}, {"skills.timing"}),
        "resources": (
            "Управление ресурсами", {"ресурсы", "управление ресурсами", "экономика"},
            {"mechanics.resources"},
        ),
        "sorting": ("Сортировка", {"сортировка"}, {"mechanics.matching"}),
        "logistics": ("Логистика", {"логистика", "транспорт"}, set()),
        "assembly": (
            "Сборка и настройка", {"механизмы", "строительство", "настройка", "ремесло"},
            {"actions.assembly", "mechanics.construction", "mechanics.tuning", "mechanics.crafting"},
        ),
        "collection": ("Коллекционирование", {"коллекционирование"}, {"motivation.collection"}),
        "search": ("Поиск и инвентарь", {"поиск", "инвентарь"}, set()),
    },
    "skills": {
        "logic": ("Логика", {"логика", "паттерны"}, {"skills.logic"}),
        "reaction": ("Реакция", {"реакция"}, {"skills.timing"}),
        "accuracy": ("Точность", {"точность"}, {"skills.precision"}),
        "planning": ("Планирование", {"планирование"}, {"skills.planning"}),
        "observation": ("Наблюдательность", {"наблюдение"}, set()),
        "memory": ("Память", {"память"}, set()),
    },
    "spaces": {
        "space": ("Космос", {"космос"}, {"spaces.outer_space"}),
        "sea": ("Море", {"море"}, {"spaces.coast"}),
        "city": ("Город", {"город"}, {"spaces.city"}),
        "garden": ("Сад", {"сад"}, {"spaces.garden"}),
        "forest": ("Лес", {"лес"}, set()),
    },
    "goal": {
        "solve": ("Решить задачу", {"логика", "паттерны", "сортировка"}, {"skills.logic", "mechanics.matching"}),
        "explore": ("Исследовать мир", {"исследование", "сюжет"}, {"actions.exploration"}),
        "create": (
            "Собрать и настроить", {"строительство", "настройка", "ремесло"},
            {"actions.assembly", "mechanics.crafting", "mechanics.item_creation", "mechanics.tuning"},
        ),
        "collect": ("Собрать коллекцию", {"коллекционирование"}, {"motivation.collection"}),
    },
    "mood": {
        "calm": ("Спокойное", {"наблюдение", "сад"}, {"paces.deliberate"}),
        "dynamic": ("Динамичное", {"реакция", "скорость", "тайминг"}, {"paces.fast"}),
        "curious": ("Любопытное", {"исследование", "поиск", "паттерны"}, {"actions.exploration"}),
    },
}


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
        return self.kind, self.filters.get(THEMES.get(self.kind, ""))


class ModeOption(BaseModel):
    value: str
    label: str


class ModeState(BaseModel):
    selection: ModeSelection
    options: dict[str, list[ModeOption]]


def valid_mode(selection: ModeSelection, options: dict[str, list[ModeOption]]) -> bool:
    if selection.kind == "general":
        return not selection.filters
    primary = THEMES.get(selection.kind)
    if primary and primary not in selection.filters:
        return False
    if not primary and not (selection.filters or selection.time_minutes):
        return False
    fields = {primary, "goal", "mood"}
    return all(
        field in fields and any(option.value == value for option in options[field])
        for field, value in selection.filters.items()
    )


@dataclass(frozen=True)
class Match:
    labels: tuple[str, ...]
    fits_time: bool


class ModeRecommender:
    def __init__(self, catalog: Catalog, artifacts: Artifacts):
        self.catalog = catalog
        self.engine = RecommendationEngine(
            catalog.rows, features=[row.model_dump() for row in artifacts.rows] or None
        )
        self.tags = artifacts.tags
        self.mechanic_ids = {key for key, tag in self.tags.items() if tag.group == "mechanics"}
        source_tags = {
            game_id: {tag.strip().casefold() for tag in game.source_tags}
            for game_id, game in catalog.games.items()
        }
        modeled = {
            row.game_id: {tag_id for tag_id, score in row.scores.items() if score > 0}
            for row in artifacts.rows
        }
        self.topic_games = {
            (field, value): {
                game_id for game_id, native in source_tags.items()
                if native & native_tags or modeled.get(game_id, set()) & tag_ids
            }
            for field, topics in TOPICS.items()
            for value, (_, native_tags, tag_ids) in topics.items()
        }
        self.topic_options = {
            field: [
                ModeOption(value=value, label=label)
                for value, (label, _, _) in topics.items()
                if self.topic_games[field, value]
            ]
            for field, topics in TOPICS.items()
        }

    def options(
        self, preferred_genres: list[str], shown: set[str], selection: ModeSelection
    ) -> dict[str, list[ModeOption]]:
        familiar = set(preferred_genres)
        for game_id in shown.intersection(self.catalog.games):
            familiar.update(self.catalog.games[game_id].genres)
        new_genres = set(self.catalog.genres) - familiar
        if selection.kind == "explore":
            genre = selection.filters["genre"]
            if genre in self.catalog.genres:
                new_genres.add(genre)
        return {
            **self.topic_options,
            "genre": [ModeOption(value=genre, label=genre) for genre in sorted(new_genres)],
        }

    def rank(
        self, selection: ModeSelection, profile: Profile, session: Profile, excluded_ids: set[str]
    ) -> tuple[list[RankedGame], dict[str, Match], bool]:
        matches = {}
        for game_id, game in self.catalog.games.items():
            if game_id in excluded_ids:
                continue
            match = self.match(selection, game)
            if match is not None:
                matches[game_id] = match
        if not matches:
            return [], {}, False

        priors = {
            tag_id
            for field, value in selection.filters.items()
            if field in TOPICS
            for tag_id in TOPICS[field][value][2]
        }
        ranked = self.engine.rank_details(
            profile, excluded_ids | (self.catalog.games.keys() - matches.keys()), limit=len(matches),
            session=session if selection.temporary else None, tag_prior=priors,
            tag_focus=self.mechanic_ids if selection.kind == "explore" else None,
        )
        diverse_start = (
            not selection.temporary and not excluded_ids and not any(profile.values())
            and len({len(game.genres) for game in self.catalog.games.values()}) > 1
        )

        def priority(item):
            game_id = item["game_id"]
            match = matches[game_id]
            diversity = len(self.catalog.games[game_id].genres) if diverse_start else 0
            return match.fits_time, len(match.labels), item["score"], diversity

        ranked.sort(key=priority, reverse=True)
        return ranked, matches, diverse_start

    def match(self, selection: ModeSelection, game: Game) -> Match | None:
        budget = selection.time_minutes
        duration = game.session_minutes
        if budget is not None and duration is not None and duration > budget:
            return None
        primary = THEMES.get(selection.kind)
        if primary == "genre" and selection.filters["genre"] not in game.genres:
            return None
        matched = {
            field: TOPICS[field][value][0]
            for field, value in selection.filters.items()
            if field in TOPICS and game.game_id in self.topic_games[field, value]
        }
        if primary and primary != "genre" and primary not in matched:
            return None
        if selection.kind == "context" and selection.filters and not matched:
            return None
        labels = ("Новый жанр",) if primary == "genre" else ()
        return Match(labels + tuple(matched.values()), budget is not None and duration is not None)

    def recommend(
        self,
        selection: ModeSelection,
        profile: Profile,
        session: Profile,
        excluded: set[str],
        feedback: RecentFeedback | None,
    ) -> tuple[str, Explanation] | None:
        ranked, matches, diverse_start = self.rank(selection, profile, session, excluded)
        if not ranked:
            return None
        chosen = ranked[0]
        game_id = chosen["game_id"]
        match = matches[game_id]
        reasons = [f"Подходит по выбору «{label}»." for label in match.labels if label != "Новый жанр"]
        if selection.kind == "explore":
            reasons.insert(0, "Игра из выбранного нового жанра.")
        if match.fits_time:
            reasons.append("Указанная длительность укладывается в выбранное время.")
        positive = sorted(
            (key for key, value in chosen["blocks"].items() if value > 1e-8),
            key=chosen["blocks"].__getitem__,
            reverse=True,
        )
        reasons.extend(POSITIVE_BLOCK_REASONS[key] for key in positive[:2])
        if not reasons:
            if diverse_start:
                reasons.append("Подбор начинается с игры нескольких жанров.")
            elif any(abs(value) > 1e-8 for value in chosen["blocks"].values()):
                reasons.append("В порядке показа учтены ваши реакции на похожие игры.")
            else:
                reasons.append("При равном приоритете действует порядок каталога.")

        mechanics = self.mechanic_influences(chosen["tags"])
        if selection.kind == "mechanics" and not mechanics:
            mechanics = [Influence(label=match.labels[0], direction="up")]
        change = None
        if feedback:
            previous, _, _ = self.rank(
                selection,
                profile if feedback.temporary else feedback.previous_profile(profile),
                feedback.previous_profile(session) if feedback.temporary else session,
                excluded,
            )
            position, prior = next(
                (index, item) for index, item in enumerate(previous, 1) if item["game_id"] == game_id
            )
            changes = {key: value - prior["blocks"][key] for key, value in chosen["blocks"].items()}
            change = ReactionChange(
                title=self.catalog.games[feedback.game_id].title, reaction=feedback.reaction,
                scope="session" if feedback.temporary else "profile",
                position_before=position, position_after=1, signals=influences(changes, BLOCK_NAMES),
            )
        return game_id, Explanation(
            reasons=reasons, interests=influences(chosen["genres"], {}),
            mechanics=mechanics, change=change,
        )

    def mechanic_influences(self, values: dict[str, float]) -> list[Influence]:
        mechanics = {key: value for key, value in values.items() if key in self.mechanic_ids}
        return influences(mechanics, {key: self.tags[key].label for key in mechanics})
