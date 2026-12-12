import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field, FiniteFloat, StrictBool

from .catalog import FIXTURES, PROCESSED, Catalog, NonEmpty

BUNDLED_ARTIFACTS = FIXTURES / "taxonomy_induction"
DEMO_FEATURES = FIXTURES / "recommendation_demo" / "game_features.jsonl"
RANKING_FIELDS = ("game_id", "title", "description", "how_to_play", "genres", "source_tags")
logger = logging.getLogger(__name__)
Score = Annotated[FiniteFloat, Field(strict=True)]


class TaxonomyTag(BaseModel):
    id: NonEmpty
    group: NonEmpty
    label: NonEmpty


class Taxonomy(BaseModel):
    version: NonEmpty
    tags: list[TaxonomyTag]


class FeatureRow(BaseModel):
    game_id: NonEmpty
    taxonomy_version: NonEmpty | None = None
    model_version: NonEmpty | None = None
    scores: dict[str, Score] = Field(default_factory=dict)
    unknowns: list[str] = Field(default_factory=list)
    synthetic: StrictBool | None = None
    semantic_model_version: NonEmpty | None = None
    semantic_embedding: Annotated[list[Score], Field(min_length=1)] | None = None
    source_tag_titles: dict[NonEmpty, NonEmpty] | None = None


@dataclass
class Artifacts:
    taxonomy: Taxonomy | None = None
    rows: list[FeatureRow] = field(default_factory=list)

    @property
    def tags(self) -> dict[str, TaxonomyTag]:
        return {tag.id: tag for tag in self.taxonomy.tags} if self.taxonomy else {}

    def engine_rows(self) -> list[dict]:
        tags = self.tags
        rows = []
        for row in self.rows:
            values = row.model_dump(exclude_none=True)
            grouped = {}
            for tag_id, score in row.scores.items():
                grouped.setdefault(tags[tag_id].group, {})[tag_id] = score
            values["scores_by_group"] = grouped
            values["tag_titles"] = {tag_id: tags[tag_id].label for tag_id in row.scores}
            rows.append(values)
        return rows


def bundled_catalog_matches(catalog: Catalog) -> bool:
    if not catalog.synthetic:
        return False
    source = json.loads((FIXTURES / "dev_catalog.json").read_text(encoding="utf-8"))
    expected = {
        row["game_id"]: tuple(row.get(field) for field in RANKING_FIELDS) for row in source
    }
    actual = {
        row["game_id"]: tuple(row.get(field) for field in RANKING_FIELDS) for row in catalog.rows
    }
    return actual == expected


def load_artifacts(
    catalog: Catalog, features: Path | None = None, taxonomy: Path | None = None
) -> Artifacts:
    if features is None:
        features = PROCESSED / "game_features.jsonl"
        if not features.exists() and bundled_catalog_matches(catalog):
            features = DEMO_FEATURES if DEMO_FEATURES.is_file() else BUNDLED_ARTIFACTS / features.name
    if taxonomy is None:
        taxonomy = (
            BUNDLED_ARTIFACTS / "taxonomy.json"
            if features.resolve() == DEMO_FEATURES else features.with_name("taxonomy.json")
        )
    if not features.exists():
        return Artifacts()
    rows = [
        FeatureRow.model_validate_json(line)
        for line in features.read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]
    if not rows:
        return Artifacts()

    labeled = [row for row in rows if row.taxonomy_version or row.scores or row.unknowns]
    if labeled and not taxonomy.is_file():
        raise ValueError(f"Файл {features} требует таксономию {taxonomy}")
    dictionary = Taxonomy.model_validate_json(taxonomy.read_bytes()) if taxonomy.is_file() else None
    artifacts = Artifacts(dictionary, rows)
    tags = artifacts.tags
    if dictionary is not None and len(tags) != len(dictionary.tags):
        raise ValueError(f"{taxonomy}: повторяющийся ID характеристики")
    ids = {row.game_id for row in rows}
    if len(ids) != len(rows):
        raise ValueError(f"{features}: повторяющийся game_id")
    if unknown := ids - catalog.games.keys():
        raise ValueError(f"{features}: game_id вне каталога: {', '.join(sorted(unknown))}")
    if labeled and {row.taxonomy_version for row in labeled} != {dictionary.version}:
        raise ValueError(f"{features}: версия признаков не совпадает с таксономией")
    if len({row.model_version for row in labeled}) > 1:
        raise ValueError(f"{features}: признаки содержат разные версии модели")
    semantic = [row for row in rows if row.semantic_embedding is not None]
    versions = {row.semantic_model_version for row in semantic}
    if semantic and (len(versions) != 1 or None in versions):
        raise ValueError(f"{features}: нужна единая версия модели семантики")
    tag_ids = tags.keys()
    for row in rows:
        if row.synthetic is not None and row.synthetic != catalog.games[row.game_id].synthetic:
            raise ValueError(f"{features}: флаг synthetic расходится для {row.game_id}")
        if invalid := (row.scores.keys() | set(row.unknowns)) - tag_ids:
            raise ValueError(f"{features}: неизвестные характеристики для {row.game_id}: {sorted(invalid)}")
    if missing := catalog.games.keys() - ids:
        logger.warning("Дополнительные признаки отсутствуют для %s игр", len(missing))
    return artifacts
