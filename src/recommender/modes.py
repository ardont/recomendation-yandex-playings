"""The product's mode and topic IDs mapped to available catalog evidence."""

from dataclasses import dataclass
from unicodedata import normalize


@dataclass(frozen=True)
class Topic:
    title: str
    source_titles: str
    taxonomy_ids: str = ""

    def matches(self, sources, taxonomy):
        return bool(
            sources.intersection(self.source_titles.split("|"))
            or taxonomy.intersection(self.taxonomy_ids.split())
        )


def source_name(title):
    return normalize("NFKC", title).strip().casefold().replace("ё", "е")


TOPICS = {
    "mechanics": {
        "timing": Topic("Тайминг", "тайминг", "skills.timing"),
        "resources": Topic("Управление ресурсами", "ресурсы|управление ресурсами|экономика", "mechanics.resources"),
        "sorting": Topic("Сортировка", "сортировка", "mechanics.matching"),
        "logistics": Topic("Логистика", "логистика|транспорт"),
        "assembly": Topic("Сборка и настройка", "механизмы|строительство|настройка|ремесло",
                          "actions.assembly mechanics.construction mechanics.tuning mechanics.crafting"),
        "collection": Topic("Коллекционирование", "коллекционирование", "motivation.collection"),
        "search": Topic("Поиск и инвентарь", "поиск|инвентарь"),
    },
    "skills": {
        "logic": Topic("Логика", "логика|паттерны", "skills.logic"),
        "reaction": Topic("Реакция", "реакция"),
        "accuracy": Topic("Точность", "точность", "skills.precision"),
        "planning": Topic("Планирование", "планирование", "skills.planning"),
        "observation": Topic("Наблюдательность", "наблюдение"),
        "memory": Topic("Память", "память"),
    },
    "spaces": {
        "space": Topic("Космос", "космос", "spaces.outer_space"),
        "sea": Topic("Море", "море", "spaces.coast"),
        "city": Topic("Город", "город", "spaces.city"),
        "garden": Topic("Сад", "сад", "spaces.garden"),
        "forest": Topic("Лес", "лес"),
    },
    "goal": {
        "solve": Topic("Решить задачу", "логика|паттерны|сортировка", "skills.logic mechanics.matching"),
        "explore": Topic("Исследовать мир", "исследование|сюжет", "actions.exploration"),
        "create": Topic("Собрать и настроить", "строительство|настройка|ремесло",
                        "mechanics.construction mechanics.crafting mechanics.tuning actions.assembly"),
        "collect": Topic("Собрать коллекцию", "коллекционирование", "motivation.collection"),
    },
    "mood": {
        "calm": Topic("Спокойное", "наблюдение|сад", "paces.deliberate mood.calm"),
        "dynamic": Topic("Динамичное", "реакция|скорость|тайминг", "paces.fast mood.dynamic"),
        "curious": Topic("Любопытное", "исследование|поиск|паттерны", "actions.exploration mood.curious"),
    },
}
PRIMARY_FILTER = {"mechanics": "mechanics", "skills": "skills", "spaces": "spaces", "explore": "genre"}
CONTEXT_FIELDS = ("goal", "mood")
MODE_FIELDS = {
    "general": (),
    "context": CONTEXT_FIELDS,
    **{mode: (field, *CONTEXT_FIELDS) for mode, field in PRIMARY_FILTER.items()},
}


def _topic_matches(topic, source_rows, taxonomy_rows):
    return {index for index, (sources, taxonomy) in enumerate(zip(source_rows, taxonomy_rows, strict=True))
            if topic.matches(sources, taxonomy)}


def matching_topics(source_rows, taxonomy_rows):
    source_names = [{source_name(title) for title in tags.values()} for tags in source_rows]
    taxonomy_ids = [set(scores) for scores in taxonomy_rows]
    return {
        field: {key: _topic_matches(topic, source_names, taxonomy_ids) for key, topic in topics.items()}
        for field, topics in TOPICS.items()
    }
