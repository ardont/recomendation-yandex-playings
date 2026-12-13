"""Recompute the enrichment demonstration from Agent A's published snapshots."""

import json
import os
from functools import cached_property
from pathlib import Path

from src.recommender.io import read_json

from .artifacts import Artifacts, BUNDLED_ARTIFACTS, DEMO_FEATURES, load_artifacts
from .carousel_ranking import Context, ShelfRanker, load_evidence
from .catalog import FIXTURES, Catalog
from .modes import ModeRecommender
from .release_snapshot import is_sha, load_release_snapshot

STAGES = {
    "description": "Описание",
    "instructions": "Описание и инструкция",
    "final": "Описание, инструкция и синтетические отзывы",
}


class EnrichmentDemo:
    @cached_property
    def base(self):
        catalog = Catalog(FIXTURES / "dev_catalog.json")
        artifacts = load_artifacts(catalog, DEMO_FEATURES, BUNDLED_ARTIFACTS / "taxonomy.json")
        return ModeRecommender(catalog, artifacts)

    @cached_property
    def snapshots(self):
        configured = os.environ.get("RECO_ENRICHMENT_DEMO_PATH")
        root = Path(configured) if configured else FIXTURES / "enrichment" / "handoff"
        if not root.is_dir():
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


    @cached_property
    def real_replay(self):
        configured = os.environ.get("RECO_STAGE7_ENRICHMENT_REPLAY")
        if not configured:
            return None

        path = Path(configured)
        report = read_json(path)
        if report.get("synthetic") is not False or not report.get("stages"):
            raise ValueError("Для этой демонстрации нужен журнал реальных ревизий")
        game_id = report["game_id"]
        root = path.parent / "store" / "snapshots"
        steps = [(stage["step"], stage["snapshot_id"]) for stage in report["stages"]]
        if report.get("separate_initial_upsert"):
            first_id = steps[0][1]
            if not is_sha(first_id):
                raise ValueError("Недействительный ID ревизии")
            parent = read_json(root / first_id / "manifest.json").get("parent_snapshot_id")
            steps.insert(0, ("before", parent))

        rows = []
        title = None
        context = Context(mood="dynamic", theme="race")
        for step, snapshot_id in steps:
            if not is_sha(snapshot_id):
                raise ValueError("Недействительный ID ревизии")
            verified = load_release_snapshot(root / snapshot_id)
            if verified.snapshot_id != snapshot_id:
                raise ValueError("Снимок не соответствует журналу ревизий")
            game = verified.catalog.games.get(game_id)
            row = {
                "step": step, "snapshot_id": snapshot_id, "available": game is not None, "item": None,
                "aspects": verified.evidence.get(game_id, {}).get("aspects", []),
            }
            if game:
                title = game.title
                ranker = ShelfRanker(ModeRecommender(verified.catalog, verified.artifacts), verified.evidence,
                                     verified_catalog=True)
                feed = ranker.rank_feed("today", "1", {}, {}, set(), context, limit_items=len(verified.catalog.games))
                for position, item in enumerate(feed["items"] if feed else (), 1):
                    if item["game_id"] == game_id:
                        row["item"] = {
                            "position": position, "candidate_count": len(feed["items"]),
                            "score": item["score"], "contributions": item["contributions"],
                        }
                        break
            rows.append(row)
        if title is None:
            raise ValueError("Игра отсутствует во всех ревизиях")
        return {"game_id": game_id, "title": title, "synthetic": False, "stages": rows}
