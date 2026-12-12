import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field, FiniteFloat, StrictBool

from .catalog import FIXTURES, PROCESSED, Catalog, NonEmpty

BUNDLED_ARTIFACTS = FIXTURES / "taxonomy_induction"
RANKING_FIELDS = ("game_id", "title", "description", "how_to_play", "genres", "source_tags")
logger = logging.getLogger(__name__)


class TaxonomyTag(BaseModel):
    id: NonEmpty
    group: NonEmpty
    label: NonEmpty


class Taxonomy(BaseModel):
    version: NonEmpty
    tags: list[TaxonomyTag]


class FeatureRow(BaseModel):
    game_id: NonEmpty
    taxonomy_version: NonEmpty
    model_version: NonEmpty
    scores: dict[str, Annotated[FiniteFloat, Field(strict=True)]]
    unknowns: list[str]
    synthetic: StrictBool | None = None


@dataclass
class Artifacts:
    taxonomy: Taxonomy | None = None
    rows: list[FeatureRow] = field(default_factory=list)

    @property
    def tags(self) -> dict[str, TaxonomyTag]:
        return {tag.id: tag for tag in self.taxonomy.tags} if self.taxonomy else {}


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
            features = BUNDLED_ARTIFACTS / features.name
    taxonomy = taxonomy or features.with_name("taxonomy.json")
    if not features.exists():
        return Artifacts()
    rows = [
        FeatureRow.model_validate_json(line)
        for line in features.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not rows:
        return Artifacts()

    if not taxonomy.is_file():
        raise ValueError(f"Файл {features} требует таксономию {taxonomy}")
    artifacts = Artifacts(Taxonomy.model_validate_json(taxonomy.read_bytes()), rows)
    if len(artifacts.tags) != len(artifacts.taxonomy.tags):
        raise ValueError(f"{taxonomy}: повторяющийся ID характеристики")
    ids = {row.game_id for row in rows}
    if len(ids) != len(rows):
        raise ValueError(f"{features}: повторяющийся game_id")
    if unknown := ids - catalog.games.keys():
        raise ValueError(f"{features}: game_id вне каталога: {', '.join(sorted(unknown))}")
    if {row.taxonomy_version for row in rows} != {artifacts.taxonomy.version}:
        raise ValueError(f"{features}: версия признаков не совпадает с таксономией")
    if len({row.model_version for row in rows}) != 1:
        raise ValueError(f"{features}: признаки содержат разные версии модели")
    tag_ids = artifacts.tags.keys()
    for row in rows:
        if row.synthetic is not None and row.synthetic != catalog.games[row.game_id].synthetic:
            raise ValueError(f"{features}: флаг synthetic расходится для {row.game_id}")
        if invalid := (row.scores.keys() | set(row.unknowns)) - tag_ids:
            raise ValueError(f"{features}: неизвестные характеристики для {row.game_id}: {sorted(invalid)}")
    if missing := catalog.games.keys() - ids:
        logger.warning("Ранжирование по TF-IDF и жанрам для %s игр без строки признаков", len(missing))
    return artifacts
