from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .catalog import Catalog, Game, NonEmpty
from .ranking import Profile, RankedGame

ModeKind = Literal["general", "mechanics", "skills", "spaces", "context", "explore"]
MODE_FIELDS = {
    "general": (),
    "mechanics": ("mechanics",),
    "skills": ("skills",),
    "spaces": ("spaces",),
    "context": ("goal", "mood"),
    "explore": ("genre",),
}

# Each topic is tied to source tags in the catalog.
TOPICS = {
    "mechanics": {
        "timing": ("Тайминг", {"тайминг"}),
        "resources": ("Управление ресурсами", {"ресурсы", "управление ресурсами", "экономика"}),
        "sorting": ("Сортировка", {"сортировка"}),
        "logistics": ("Логистика", {"логистика", "транспорт"}),
        "assembly": ("Сборка и настройка", {"механизмы", "строительство", "настройка", "ремесло"}),
        "collection": ("Коллекционирование", {"коллекционирование"}),
        "search": ("Поиск и инвентарь", {"поиск", "инвентарь"}),
    },
    "skills": {
        "logic": ("Логика", {"логика", "паттерны"}),
        "reaction": ("Реакция", {"реакция"}),
        "accuracy": ("Точность", {"точность"}),
        "planning": ("Планирование", {"планирование"}),
        "observation": ("Наблюдательность", {"наблюдение"}),
        "memory": ("Память", {"память"}),
    },
    "spaces": {
        "space": ("Космос", {"космос"}),
        "sea": ("Море", {"море"}),
        "city": ("Город", {"город"}),
        "garden": ("Сад", {"сад"}),
        "forest": ("Лес", {"лес"}),
    },
    "goal": {
        "solve": ("Решить задачу", {"логика", "паттерны", "сортировка"}),
        "explore": ("Исследовать мир", {"исследование", "сюжет"}),
        "create": ("Собрать и настроить", {"строительство", "настройка", "ремесло"}),
        "collect": ("Собрать коллекцию", {"коллекционирование"}),
    },
    "mood": {
        "calm": ("Спокойное", {"наблюдение", "сад"}),
        "dynamic": ("Динамичное", {"реакция", "скорость", "тайминг"}),
        "curious": ("Любопытное", {"исследование", "поиск", "паттерны"}),
    },
}
MECHANICS_TAGS = set().union(*(tags for _, tags in TOPICS["mechanics"].values()))


class ModeSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ModeKind = "general"
    filters: dict[NonEmpty, NonEmpty] = Field(default_factory=dict)


class ModeOption(BaseModel):
    value: str
    label: str


class ModeState(BaseModel):
    selection: ModeSelection
    options: dict[str, list[ModeOption]]


def valid_mode(selection: ModeSelection, options: dict[str, list[ModeOption]]) -> bool:
    if selection.kind == "general":
        return not selection.filters
    return bool(selection.filters) and all(
        field in MODE_FIELDS[selection.kind] and any(option.value == value for option in options[field])
        for field, value in selection.filters.items()
    )


class ModeRecommender:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.tags = {
            game_id: {tag.strip().casefold() for tag in game.source_tags} - {"", "synthetic"}
            for game_id, game in catalog.games.items()
        }
        self.mechanics = {game_id: tags & MECHANICS_TAGS for game_id, tags in self.tags.items()}
        available = set().union(*self.tags.values())
        self.topic_options = {
            field: [
                ModeOption(value=value, label=label)
                for value, (label, tags) in topics.items()
                if tags & available
            ]
            for field, topics in TOPICS.items()
        }

    def options(
        self, preferred_genres: list[str], shown: set[str], selection: ModeSelection
    ) -> dict[str, list[ModeOption]]:
        familiar = set(preferred_genres)
        for game_id in shown:
            game = self.catalog.games.get(game_id)
            if game is not None:
                familiar.update(game.genres)
        new_genres = set(self.catalog.genres) - familiar
        active_genre = selection.filters.get("genre") if selection.kind == "explore" else None
        if active_genre is not None and active_genre in self.catalog.genres:
            new_genres.add(active_genre)
        return {
            **self.topic_options,
            "genre": [ModeOption(value=genre, label=genre) for genre in sorted(new_genres)],
        }

    def rank(
        self,
        selection: ModeSelection,
        profile: Profile,
        session: Profile,
        excluded_ids: set[str],
        limit: int = 5,
    ) -> list[RankedGame]:
        # A new genre uses shared mechanics as the bridge from existing interests.
        tag_sets = self.mechanics if selection.kind == "explore" else self.tags
        liked = [tag_sets[game_id] for game_id in profile["likes"]]
        disliked = [tag_sets[game_id] for game_id in profile["dislikes"]]
        session_liked = [tag_sets[game_id] for game_id in session["likes"]]
        session_disliked = [tag_sets[game_id] for game_id in session["dislikes"]]
        ranked: list[RankedGame] = []
        for game_id, game in self.catalog.games.items():
            if game_id in excluded_ids:
                continue
            matches = self.matches(selection, game)
            if not matches:
                continue
            tags = tag_sets[game_id]
            interest = mean_similarity(tags, liked) - 0.75 * mean_similarity(tags, disliked)
            local = mean_similarity(tags, session_liked) - 0.75 * mean_similarity(tags, session_disliked)
            reasons = list(matches)
            if interest:
                reasons.append(f"Сходство с накопленными интересами {interest:+.2f}")
            if local:
                reasons.append(f"Реакции в текущем режиме {local:+.2f}")
            ranked.append({
                "game_id": game_id,
                "score": 5 * len(matches) + interest + 1.25 * local,
                "reasons": reasons,
            })
        return sorted(ranked, key=lambda row: row["score"], reverse=True)[:limit]

    def matches(self, selection: ModeSelection, game: Game) -> list[str]:
        if selection.kind == "explore":
            return ["Новый жанр"] if selection.filters["genre"] in game.genres else []
        tags = self.tags[game.game_id]
        matches = []
        for field, value in selection.filters.items():
            label, topic_tags = TOPICS[field][value]
            if tags & topic_tags:
                matches.append(label)
        return matches


def mean_similarity(tags: set[str], examples: list[set[str]]) -> float:
    if not tags or not examples:
        return 0.0
    return sum(len(tags & example) / len(tags | example) for example in examples) / len(examples)
