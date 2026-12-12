"""Recompute the enrichment demonstration from Agent A's published snapshots."""

import json
import os
from functools import cached_property
from pathlib import Path

from .artifacts import Artifacts, BUNDLED_ARTIFACTS, load_artifacts
from .carousel_ranking import Context, ShelfRanker, load_evidence
from .catalog import FIXTURES, Catalog
from .modes import ModeRecommender

STAGES = {
    "description": "Описание",
    "instructions": "Описание и инструкция",
    "final": "Описание, инструкция и синтетические отзывы",
}


class EnrichmentDemo:
    def __init__(self, base_modes):
        self.base = base_modes

    @cached_property
    def snapshots(self):
        configured = os.environ.get("RECO_ENRICHMENT_DEMO_PATH")
        root = Path(configured) if configured else FIXTURES / "enrichment" / "handoff"
        if not self.base.catalog.synthetic or not root.is_dir():
            return []
        return [self.snapshot(root / key, key, label) for key, label in STAGES.items()
                if (root / key / "catalog_ml.json").is_file()]

    def snapshot(self, directory, key, label):
        extra = Catalog(directory / "catalog_ml.json")
        taxonomy = directory / "taxonomy.json"
        if not taxonomy.is_file():
            taxonomy = BUNDLED_ARTIFACTS / "taxonomy.json"
        new = load_artifacts(extra, directory / "game_features.jsonl", taxonomy)
        evidence = load_evidence(directory / "game_evidence.jsonl", extra)
        if not extra.synthetic or any(not row["synthetic"] for row in evidence.values()):
            raise ValueError("Исследовательская демонстрация ожидает синтетические снимки.")
        features = [row for row in self.base.artifacts.rows if row.game_id not in extra.games]
        old = self.base.artifacts.taxonomy
        if old is not None and new.taxonomy is not None and old.version != new.taxonomy.version:
            raise ValueError("Демонстрационным признакам нужна таксономия витрины.")
        artifacts = Artifacts(new.taxonomy or old, features + new.rows)
        base = [row for row in self.base.catalog.rows if row["game_id"] not in extra.games]
        catalog = Catalog.from_rows(base + extra.rows)
        ranker = ShelfRanker(ModeRecommender(catalog, artifacts), evidence)
        cold = {"genres": [], "likes": [], "dislikes": []}
        # Both published snapshots face the same request for the newly evidenced aspect.
        context = Context(theme="aspect:skills.logic")
        rows = ranker.rank(cold, cold, set(), context, limit_rows=8, limit_items=max(7, len(catalog.games)))
        output = []
        for game_id, game in extra.games.items():
            memberships = []
            for row in rows:
                for index, item in enumerate(row["items"], 1):
                    if item["game_id"] == game_id:
                        memberships.append({
                            "title": row["title"], "feed_id": row["feed_id"], "position": index,
                            "score": item["score"], "contributions": item["contributions"],
                        })
                        break
            output.append({
                "game_id": game_id, "title": game.title, "evidence": evidence.get(game_id),
                "memberships": memberships,
            })
        return {"stage": key, "label": label, "algorithm_version": ranker.algorithm_version, "games": output}

    @cached_property
    def trace(self):
        path = FIXTURES / "enrichment" / "demo_trace.json"
        if not path.is_file():
            return []
        result = json.loads(path.read_text(encoding="utf-8"))
        return result["stages"] if result.get("synthetic") is True else []
