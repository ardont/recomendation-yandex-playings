"""Read catalog and v0 feature files, including the Data Engineering dictionary."""

import csv
import json
import os
import tempfile
from pathlib import Path


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_jsonl(path):
    with Path(path).open(encoding="utf-8-sig") as file:
        return [json.loads(line) for line in file if line.strip()]


def read_source_tags(path):
    path = Path(path)
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
    else:
        rows = read_json(path)
    if not isinstance(rows, list):
        raise ValueError("Словарь исходных тегов должен содержать массив записей с tag_id и title")
    titles = {}
    for row in rows:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(key), str) and row[key].strip() for key in ("tag_id", "title")
        ):
            raise ValueError("В словаре исходных тегов нужны строковые tag_id и title")
        tag_id, title = row["tag_id"].strip(), row["title"].strip()
        if titles.setdefault(tag_id, title) != title:
            raise ValueError(f"Противоречивые названия исходного тега {tag_id}")
    return titles


def write_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        staging = Path(folder) / path.name
        with staging.open("w", encoding="utf-8") as file:
            for row in rows:
                file.write(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        os.replace(staging, path)
