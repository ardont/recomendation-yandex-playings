"""Observed signals used to decide feed membership."""

import json
from collections.abc import Mapping
from math import isfinite
from pathlib import Path

from .modes import source_name


TOPICS = {
    "think": (
        {"skills.logic": .98, "mechanics.matching": .72, "skills.planning": .65},
        {"логика": .95, "дедукция": .95, "паттерны": .78, "сортировка": .66,
         "планирование": .67, "улики": .90, "расследование": .86},
        {"логическая задача": .86, "проверяйте версии": .80, "сопоставляйте улики": .82},
    ),
    "reaction": (
        {"skills.timing": .88, "paces.fast": .91, "actions.driving": .67},
        {"реакция": .98, "тайминг": .74, "ритм": .82, "ускорение": .68},
        {"нажимайте вовремя": .84, "в момент": .70, "реагируйте": .84},
    ),
    "relax": (
        {"paces.deliberate": .87, "mood.calm": .95},
        {"спокойная игра": .95, "без таймера": .94, "неспешно": .88, "спокойный темп": .95},
        {"без таймера": .90, "без спешки": .84, "своем темпе": .90, "неспешно": .83},
    ),
    "collection": (
        {"motivation.collection": .96},
        {"коллекционирование": .98, "коллекция": .89, "альбом": .76},
        {"пополните альбом": .86, "пополняйте коллекцию": .89},
    ),
    "explore": (
        {"actions.exploration": .95},
        {"исследование": .92, "разведка": .86, "открытие маршрутов": .85},
        {"исследуйте": .74},
    ),
    "create": (
        {"actions.assembly": .95, "mechanics.crafting": .92, "mechanics.tuning": .85,
         "mechanics.construction": .83},
        {"сборка": .94, "ремесло": .83, "настройка": .81, "конструирование": .90},
        {"соберите механизм": .85, "установите детали": .83},
    ),
    "plan": (
        {"skills.planning": .90, "mechanics.resources": .92},
        {"логистика": .90, "планирование": .92, "ресурсы": .87, "управление ресурсами": .94},
        {},
    ),
}

ALIASES = {
    "logic": "think", "deduction": "think", "solve": "think", "подумать": "think",
    "react": "reaction", "dynamic": "reaction", "timing": "reaction", "на реакцию": "reaction",
    "calm": "relax", "спокойное": "relax", "расслабиться": "relax",
    "collect": "collection", "коллекции": "collection", "собрать коллекцию": "collection",
    "curious": "explore", "исследовать": "explore", "surprise": "explore",
    "assemble": "create", "craft": "create", "собрать": "create",
    "resources": "plan", "planning": "plan", "спланировать": "plan",
}


def number(value, lower=0, upper=1):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and isfinite(value) and lower <= value <= upper)


def context_values(context):
    def key(value):
        if not isinstance(value, str) or not value.strip():
            return None
        value = source_name(value)
        return ALIASES.get(value, value)

    terms = tuple(dict.fromkeys(key(context.get(field)) for field in ("goal", "mood", "theme")))
    time = context.get("time_minutes")
    return tuple(value for value in terms if value), float(time) if number(time, 0.01, float("inf")) else None


def block_keys(block, index, normalize=False):
    if not block.known[index]:
        return frozenset()
    row = block.matrix[index]
    names = (block.names[position] for position, value in zip(row.indices, row.data, strict=True) if value > 0)
    if normalize:
        return frozenset(source_name((block.titles or {}).get(name, name)) for name in names)
    return frozenset(names)


def _sidecar_rows(source):
    if source is None:
        return ()
    if isinstance(source, (str, Path)):
        with Path(source).open(encoding="utf-8-sig") as file:
            return [json.loads(line) for line in file if line.strip()]
    if isinstance(source, Mapping):
        return [dict(row, game_id=game_id) for game_id, row in source.items()]
    return source


class FeedEvidence:
    def __init__(self, engine, source):
        sidecar = {}
        for row in _sidecar_rows(source):
            game_id = row["game_id"]
            if game_id in sidecar:
                raise ValueError(f"{game_id}: два снимка evidence в одном поколении")
            sidecar[game_id] = row
        self.traits, self.topics, self.labels, self.timing, self.versions = {}, {}, {}, {}, {}
        self.aspect_titles = engine.blocks["legacy_taxonomy"].titles or {}
        for index, game_id in enumerate(engine.game_ids):
            row = sidecar.get(game_id, {})
            acts = dict.fromkeys(block_keys(engine.blocks["legacy_taxonomy"], index), 1.0)
            for aspect in row.get("aspects") or ():
                tag_id, score = aspect.get("tag_id"), aspect.get("score")
                if isinstance(tag_id, str) and number(score, -1, 1):
                    acts[tag_id] = float(score) if score >= .50 else 0
            tags = block_keys(engine.blocks["source_tags"], index, normalize=True)
            terms = block_keys(engine.blocks["tfidf"], index, normalize=True)
            self.traits[index] = {
                **{f"aspect:{tag_id}": value for tag_id, value in acts.items() if value},
                **dict.fromkeys((f"tag:{name}" for name in tags), 1.0),
            }
            self.topics[index], self.labels[index] = {}, {}
            for name, (taxonomy, raw, phrases) in TOPICS.items():
                score, key = max(
                    [(weight * acts.get(tag, 0.0), tag) for tag, weight in taxonomy.items()]
                    + [(weight, word) for word, weight in raw.items() if word in tags]
                    + [(weight, phrase) for phrase, weight in phrases.items() if phrase in terms],
                    default=(0.0, ""),
                )
                self.topics[index][name] = score
                self.labels[index][name] = (key, (engine.blocks["legacy_taxonomy"].titles or {}).get(key, key))
            properties = row.get("session_properties") or {}
            start, round_time = properties.get("startup_minutes"), properties.get("round_minutes")
            source_kind = properties.get("source_kind")
            self.timing[index] = (
                float(start + round_time) if (isinstance(source_kind, str)
                    and source_kind.strip().casefold() not in ("unknown", "", "none")
                    and number(start, 0, float("inf")) and number(round_time, .01, float("inf")))
                else None
            )
            self.versions[index] = row.get("feature_version")

    def match(self, index, key):
        if key in TOPICS:
            return self.topics[index][key]
        if key.startswith(("tag:", "aspect:")):
            return self.traits[index].get(key, 0.0)
        return max(self.traits[index].get(f"tag:{key}", 0.0), self.traits[index].get(f"aspect:{key}", 0.0))

    def label(self, index, key):
        if key.startswith("aspect:"):
            tag = key.removeprefix("aspect:")
            return key, self.aspect_titles.get(tag, tag)
        return self.labels[index].get(key, (key, key.removeprefix("tag:")))
