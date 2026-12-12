"""Project tag labels and describe the catalog used by NLP."""

from collections import Counter, defaultdict
from html import escape
from itertools import combinations
from statistics import mean, median

from .catalog import ImportResult


def catalog_for_ml(catalog: list[dict], tags: dict[str, dict]) -> list[dict]:
    return [
        {
            **game,
            "source_tag_ids": game["source_tags"],
            "source_tags": list(dict.fromkeys(
                tags[tag_id]["title"] for tag_id in game["source_tags"] if tag_id in tags
            )),
        }
        for game in catalog
    ]


def _summary(lengths: list[int]) -> dict:
    return {
        "min": min(lengths, default=None),
        "median": median(lengths) if lengths else None,
        "mean": round(mean(lengths), 2) if lengths else None,
        "max": max(lengths, default=None),
    }


def _text_lengths(catalog: list[dict], field: str) -> dict:
    texts = [game[field] for game in catalog if game[field]]
    return {
        "present": len(texts),
        "characters": _summary([len(text) for text in texts]),
        "words": _summary([len(text.split()) for text in texts]),
    }


def _duplicate_content(catalog: list[dict]) -> list[list[str]]:
    groups = defaultdict(list)
    for game in catalog:
        key = tuple(" ".join(game[field].casefold().split()) for field in ("title", "description"))
        groups[key].append(game["game_id"])
    return [game_ids for game_ids in groups.values() if len(game_ids) > 1]


def dataset_statistics(result: ImportResult, tags: dict[str, dict], input_sha256: dict[str, str]) -> dict:
    catalog, quality = result.catalog, result.report
    tag_counts = Counter()
    pairs = Counter()
    for game in catalog:
        ids = sorted(set(game["source_tags"]))
        tag_counts.update(ids)
        pairs.update(combinations(ids, 2))

    unresolved = sorted(tag_counts.keys() - tags.keys())
    tag_ids = sorted(tags.keys() | tag_counts.keys(), key=lambda tag_id: (-tag_counts[tag_id], tag_id))
    matrix = quality["matrix"]
    cells = matrix["cells"]
    return {
        "source": quality["source"],
        "input_sha256": input_sha256,
        "games": {
            "total": len(catalog),
            "synthetic": quality["synthetic_games"],
            "non_synthetic": quality["non_synthetic_games"],
        },
        "genre_distribution": [
            {"genre_id": genre, "games": count}
            for genre, count in sorted(quality["genre_counts"].items(), key=lambda item: (-item[1], item[0]))
        ],
        "tag_coverage": {
            "dictionary_entries": len(tags),
            "used_dictionary_ids": len(tag_counts) - len(unresolved),
            "unused_dictionary_ids": len(tags.keys() - tag_counts.keys()),
            "unresolved_ids": unresolved,
            "games_with_unresolved_ids": sum(
                any(tag_id not in tags for tag_id in game["source_tags"]) for game in catalog
            ),
        },
        "tag_frequency": [
            {
                "tag_id": tag_id,
                "title": tags.get(tag_id, {}).get("title"),
                "source_url": tags.get(tag_id, {}).get("source_url"),
                "games": tag_counts[tag_id],
            }
            for tag_id in tag_ids
        ],
        "tag_cooccurrence": [
            {"tag_ids": list(pair), "games": count}
            for pair, count in sorted(pairs.items(), key=lambda item: (-item[1], item[0]))
        ],
        "text_lengths": {
            field: _text_lengths(catalog, field) for field in ("description", "how_to_play")
        },
        "missing": {
            "description": sum(not game["description"] for game in catalog),
            **quality["missing_optional_fields"],
            "genres": quality["games_without_genres"],
            "source_tags": quality["games_without_source_tags"],
            "memberships": quality["games_without_memberships"],
        },
        "matrix": {
            **matrix,
            "membership_rows": quality["membership_rows"],
            "confirmed_fraction": round(matrix["confirmed_cells"] / cells, 6) if cells else None,
        },
        "duplicates": {
            "input_game_rows_merged": quality["merged_duplicate_records"],
            "game_ids": quality["duplicate_game_ids"],
            "dictionary_rows_merged": quality["tag_dictionary"]["duplicate_rows"],
            "scalar_conflicts": quality["scalar_conflicts"],
            "same_title_and_description": _duplicate_content(catalog),
        },
    }


def _cell(value) -> str:
    if value is None:
        return "—"
    text = escape(" ".join(str(value).split()))
    return text.translate({ord(char): f"&#{ord(char)};" for char in "[]|`*_~"})


def render_dataset_report(stats: dict) -> str:
    games = stats["games"]
    coverage = stats["tag_coverage"]
    matrix = stats["matrix"]
    duplicates = stats["duplicates"]
    rows = [
        "# Статистика каталога для ML",
        "",
        f"**Игры** — {games['total']}, из них {games['synthetic']} синтетических. "
        f"**Жанры** — {matrix['genres']}. **Матрица** — {matrix['confirmed_cells']} "
        f"из {matrix['cells']} ячеек с наблюдениями, {matrix['unobserved_cells']} без подтверждений.",
        "",
        f"Словарь содержит {coverage['dictionary_entries']} записей. "
        f"Используется {coverage['used_dictionary_ids']} ID из словаря. "
        f"Без названия осталось {len(coverage['unresolved_ids'])} ID "
        f"у {coverage['games_with_unresolved_ids']} игр.",
        "",
        "## Жанры",
        "",
        "| Жанр | Игры |",
        "|---|---:|",
    ]
    rows.extend(f"| {_cell(item['genre_id'])} | {item['games']} |" for item in stats["genre_distribution"])

    used = [tag for tag in stats["tag_frequency"] if tag["games"]]
    titles = {tag["tag_id"]: tag["title"] for tag in used}
    rows.extend(["", "## Частотные теги и пары", "", "| Тег | Игры |", "|---|---:|"])
    rows.extend(f"| {_cell(tag['title'] or tag['tag_id'])} | {tag['games']} |" for tag in used[:5])
    rows.extend(["", "| Пара тегов | Игры |", "|---|---:|"])
    for pair in stats["tag_cooccurrence"][:5]:
        first, second = pair["tag_ids"]
        rows.append(f"| {_cell(titles[first] or first)} + {_cell(titles[second] or second)} | {pair['games']} |")

    rows.extend([
        "",
        "## Тексты и пропуски",
        "",
        "| Поле | Непустых | Медиана в символах | Медиана в словах |",
        "|---|---:|---:|---:|",
    ])
    for field, label in (("description", "Описание"), ("how_to_play", "Как играть")):
        lengths = stats["text_lengths"][field]
        rows.append(
            f"| {label} | {lengths['present']} | {_cell(lengths['characters']['median'])} "
            f"| {_cell(lengths['words']['median'])} |"
        )
    missing = stats["missing"]
    rows.extend([
        "",
        f"Пропуски — описания {missing['description']}, инструкции {missing['how_to_play']}, "
        f"жанры {missing['genres']}, теги {missing['source_tags']}, URL изображений {missing['image_url']}, "
        f"наблюдения членства {missing['memberships']}.",
        "",
        f"Объединено {duplicates['input_game_rows_merged']} дублей входных строк и "
        f"{duplicates['dictionary_rows_merged']} повторов строк словаря. "
        f"Групп с одинаковыми названием и описанием — {len(duplicates['same_title_and_description'])}.",
        "",
        "Частоты и совместная встречаемость считаются по уникальным играм. "
        "Ячейка считается покрытой при наличии хотя бы одного наблюдения членства.",
        "",
    ])
    return "\n".join(rows)
