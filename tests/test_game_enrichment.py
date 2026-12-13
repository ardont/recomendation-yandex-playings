import json
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from src.api.catalog import Catalog
from src.enrichment.evidence import _tone
from src.enrichment.pipeline import update_snapshot
from src.ingestion.catalog import CatalogError
from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json, read_jsonl
from src.recommender.prepare import prepare
from src.taxonomy.scoring import encode_prototypes


FIXTURES = Path(__file__).resolve().parents[1] / "data/fixtures/enrichment"
GAME_ID = "enrich-beacon-archive"
PAUSE = "sessions.pause_resume"


class FixtureEncoder:
    """Four directions isolate pipeline behavior from downloaded model weights."""

    def chunks(self, value):
        return filter(None, re.split(r"(?<=[.!?])\s+", value))

    def encode(self, texts):
        features = np.zeros((len(texts), 4))
        for index, text in enumerate(texts):
            text = text.casefold()
            direction = 0 if any(word in text for word in ("пауз", "сохр", "продолж")) else 2
            features[index, 1 if "перезапуск" in text else direction] = 1
        return features


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.output = self.directory / "output"
        self.taxonomy = self._write("taxonomy.json", {
            "version": "unit-test",
            "facets": {"sessions": "Свойства сессии"},
            "tags": [{
                "id": PAUSE, "group": "sessions", "label": "Пауза",
                "definition": "После паузы можно продолжить с сохранения.",
                "synonyms": [], "positive_examples": ["Вернитесь с паузы."],
                "exclusions": ["Перезапуск игры с начала."],
            }],
        })

    def _write(self, name, data):
        path = self.directory / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def _apply(self, **kwargs):
        return update_snapshot(
            self.output, taxonomy_path=self.taxonomy, encoder_factory=FixtureEncoder, **kwargs,
        )

    def _seed(self):
        game, = read_json(FIXTURES / "catalog.json")
        self._write("base.json", [{**game, "game_id": "unchanged"}])
        manifest = read_json(FIXTURES / "package.json")
        return self._apply(package=self._write("base-package.json", {**manifest, "catalog": "base.json"}))

    def test_upsert_and_repeat_preserve_other_feature_rows(self):
        baseline = self._seed().snapshot
        first = self._apply(package=FIXTURES / "package.json")
        self.assertEqual(first.changed_game_ids, (GAME_ID,))
        self.assertEqual([row["game_id"] for row in read_json(first.snapshot / "catalog.json")], [
            "unchanged", GAME_ID,
        ])
        self.assertEqual((baseline / "game_features.jsonl").read_bytes().splitlines()[0],
                         (first.snapshot / "game_features.jsonl").read_bytes().splitlines()[0])
        revised = self._apply(package=FIXTURES / "with_instruction_package.json")
        self.assertEqual(revised.changed_game_ids, (GAME_ID,))
        self.assertEqual((first.snapshot / "game_features.jsonl").read_bytes().splitlines()[0],
                         (revised.snapshot / "game_features.jsonl").read_bytes().splitlines()[0])
        with patch("src.enrichment.pipeline._build_rows", side_effect=AssertionError("unexpected inference")):
            same = self._apply(package=FIXTURES / "with_instruction_package.json")
        self.assertEqual(same.snapshot, revised.snapshot)
        self.assertEqual(same.changed_game_ids, ())
        original, changed = [
            row for row in read_jsonl(revised.snapshot / "source_revisions.jsonl") if row["game_id"] == GAME_ID
        ]
        self.assertEqual(changed["previous_feature_version"], original["feature_version"])
        self.assertNotEqual(original["content_sha256"], changed["content_sha256"])
        self.assertTrue((revised.snapshot / "source_revisions.jsonl").read_bytes().startswith(
            (first.snapshot / "source_revisions.jsonl").read_bytes()
        ))

    def test_batch_preparation_reuses_taxonomy_prototypes(self):
        exemplar, = read_json(FIXTURES / "catalog.json")
        games = [{**exemplar, "game_id": f"game-{index}"} for index in range(7)]
        self._write("batch.json", games)
        manifest = read_json(FIXTURES / "package.json")
        package = self._write("batch-package.json", {**manifest, "catalog": "batch.json"})
        with (
            patch("src.enrichment.pipeline.CHANGED_BATCH_SIZE", 3),
            patch("src.enrichment.pipeline.encode_prototypes", wraps=encode_prototypes) as prototypes,
            patch("src.enrichment.pipeline.prepare", wraps=prepare) as prepare_batches,
        ):
            result = self._apply(package=package)
        prototypes.assert_called_once()
        self.assertEqual([len(call.args[0]) for call in prepare_batches.call_args_list], [3, 3, 1])
        self.assertEqual(
            [row["game_id"] for row in read_jsonl(result.snapshot / "game_features.jsonl")],
            [row["game_id"] for row in games],
        )

    def test_reviews_conflict_deduplication_and_unknowns(self):
        self._apply(package=FIXTURES / "package.json")
        review, *_ = read_json(FIXTURES / "reviews.json")
        spam = {**review, "text": "реклама реклама реклама реклама"}
        short = {**review, "source_ref": "fixture:short", "text": "Сложное управление"}
        supplied = self._write("reviews.json", [{**review, "author": "private name"}, spam, short])
        reviewed = self._apply(reviews_path=supplied)
        self.assertEqual(reviewed.ignored_reviews, 1)
        first, = read_jsonl(reviewed.snapshot / "game_evidence.jsonl")
        self.assertEqual(first["aspects"][0]["sentiment"], "positive")
        self.assertEqual(first["aspects"][0]["tag_id"], PAUSE)
        self.assertTrue(all(value is None for value in first["session_properties"].values()))
        conflict = self._apply(reviews_path=FIXTURES / "review_conflict.json")
        changed, = read_jsonl(conflict.snapshot / "game_evidence.jsonl")
        aspect, = changed["aspects"]
        self.assertEqual(aspect["sentiment"], "mixed")
        self.assertLess(aspect["score"], first["aspects"][0]["score"])
        self.assertLess(aspect["evidence_strength"], first["aspects"][0]["evidence_strength"])
        revisions = read_jsonl(conflict.snapshot / "source_revisions.jsonl")
        latest = revisions[-1]
        self.assertEqual({row["polarity"] for row in latest["aspect_mentions"][PAUSE]}, {"supports", "denies"})
        self.assertTrue(set(aspect["evidence_refs"]) <= latest["sources"].keys())
        short_ref, = [ref for ref, row in latest["sources"].items() if row["source_ref"] == "fixture:short"]
        self.assertEqual(latest["review_sentiment"][short_ref], "neutral")
        self.assertNotIn("private name", (conflict.snapshot / "source_revisions.jsonl").read_text())
        duplicate = self._apply(reviews_path=FIXTURES / "review_duplicate.json")
        self.assertEqual(duplicate.duplicate_reviews, 1)
        self.assertEqual(duplicate.snapshot, conflict.snapshot)
        self.assertEqual(_tone("сложное управление"), "neutral")
        self.assertEqual(_tone("не раздражает"), "neutral")
        self.assertEqual(_tone("не понравилось"), "negative")

    def test_denial_alone_does_not_assert_presence(self):
        self._apply(package=FIXTURES / "package.json")
        denied = self._apply(reviews_path=FIXTURES / "review_conflict.json")
        evidence, = read_jsonl(denied.snapshot / "game_evidence.jsonl")
        self.assertEqual(evidence["aspects"], [])
        latest = read_jsonl(denied.snapshot / "source_revisions.jsonl")[-1]
        self.assertEqual(latest["aspect_mentions"][PAUSE][0]["polarity"], "denies")

    def test_tag_dictionary_upsert_recomputes_only_referencing_game(self):
        self._seed()
        game, = read_json(FIXTURES / "catalog.json")
        self._write("game.json", [{**game, "source_tags": ["42"]}])
        package = read_json(FIXTURES / "package.json")
        first = self._apply(package=self._write("game-package.json", {**package, "catalog": "game.json"}))
        self._write("empty.json", [])
        tag = {"tag_id": "42", "title": "Пауза", "source_url": game["source_url"]}
        self._write("tags.json", [tag])
        updated = self._apply(package=self._write("tag-package.json", {
            **package, "catalog": "empty.json", "source_tags": "tags.json",
        }))
        self.assertEqual(updated.changed_game_ids, (GAME_ID,))
        game = read_json(updated.snapshot / "catalog_ml.json")[-1]
        self.assertEqual(game["source_tag_ids"], ["42"])
        self.assertEqual(game["source_tags"], ["Пауза"])
        aspect, = read_jsonl(updated.snapshot / "game_evidence.jsonl")[-1]["aspects"]
        self.assertEqual(aspect["source_kind"], "source_tags")
        self.assertEqual((first.snapshot / "game_features.jsonl").read_bytes().splitlines()[0],
                         (updated.snapshot / "game_features.jsonl").read_bytes().splitlines()[0])

    def test_explicit_session_properties_and_version_guard(self):
        self._apply(package=FIXTURES / "package.json")
        annotation = {
            "game_id": GAME_ID, "source_kind": "manual", "source_ref": "fixture:manual",
            "synthetic": True, "timestamp": "2026-12-12T11:00:00Z", "startup_minutes": 0,
            "round_minutes": 5, "can_resume": False,
        }
        result = self._apply(sessions_path=self._write("session.json", [annotation]))
        evidence, = read_jsonl(result.snapshot / "game_evidence.jsonl")
        self.assertEqual(evidence["session_properties"], {
            "startup_minutes": 0, "round_minutes": 5, "can_resume": False, "source_kind": "manual",
        })
        self._write("taxonomy.json", {**read_json(self.taxonomy), "version": "unit-test-new"})
        with self.assertRaisesRegex(CatalogError, "changed"):
            self._apply(package=FIXTURES / "package.json")
        self.assertEqual((self.output / "current").resolve(), result.snapshot)

    def test_publish_failure_keeps_previous_snapshot_and_can_retry(self):
        first = self._apply(package=FIXTURES / "package.json").snapshot
        before = (first / "manifest.json").read_bytes()
        replace = os.replace

        def fail_pointer(source, destination):
            if Path(destination) == self.output / "current":
                raise OSError("pointer failure")
            return replace(source, destination)

        with patch("src.enrichment.pipeline.os.replace", side_effect=fail_pointer):
            with self.assertRaisesRegex(OSError, "pointer failure"):
                self._apply(package=FIXTURES / "with_instruction_package.json")
        self.assertEqual((self.output / "current").resolve(), first)
        self.assertEqual((first / "manifest.json").read_bytes(), before)
        next_snapshot = self._apply(package=FIXTURES / "with_instruction_package.json").snapshot
        self.assertEqual((self.output / "current").resolve(), next_snapshot)
        self.assertNotEqual(next_snapshot, first)

    def test_feature_version_identifies_the_actual_vectors(self):
        first = self._apply(package=FIXTURES / "package.json").snapshot
        encoder = FixtureEncoder()

        class OtherNumerics(FixtureEncoder):
            def encode(self, texts):
                return -encoder.encode(texts)

        replay = update_snapshot(
            self.directory / "another-output", taxonomy_path=self.taxonomy,
            encoder_factory=OtherNumerics, package=FIXTURES / "package.json",
        ).snapshot
        before, = read_jsonl(first / "source_revisions.jsonl")
        after, = read_jsonl(replay / "source_revisions.jsonl")
        self.assertEqual(before["content_sha256"], after["content_sha256"])
        self.assertNotEqual(before["feature_sha256"], after["feature_sha256"])
        self.assertNotEqual(before["feature_version"], after["feature_version"])
        self.assertNotEqual(first.name, replay.name)


def test_actual_minilm_handoff_works_with_existing_consumers():
    folder = FIXTURES / "handoff" / "description"
    catalog = Catalog(folder / "catalog.json")
    features = read_jsonl(folder / "game_features.jsonl")
    engine = RecommendationEngine(catalog.rows, features)
    ranked = engine.rank({}, (), mode="mechanics", filters={"mechanics": "sorting"})
    assert [row["game_id"] for row in ranked] == [GAME_ID]
    assert len(features[0]["semantic_embedding"]) == 384
    assert catalog.games[GAME_ID].launch_url == f"/demo?game_id={GAME_ID}"
    assert RecommendationEngine(catalog.rows).rank({}, ())[0]["game_id"] == GAME_ID
