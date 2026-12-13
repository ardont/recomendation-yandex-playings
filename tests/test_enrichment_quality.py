import gzip
import json
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest

from scripts.count_steam_aspect_terms import count_terms
from scripts.evaluate_enrichment_sources import SOURCE_SETS, evaluate, load_labels
from scripts.replay_real_enrichment import replay
from src.enrichment.__main__ import TAXONOMY
from src.enrichment.evidence import build_aspects
from src.enrichment.phrases import AspectPhrases
from src.enrichment.pipeline import update_snapshot
from src.ingestion.catalog import CatalogError
from src.ingestion.dataset_stats import catalog_for_ml
from src.ingestion.source_package import import_source_package
from src.recommender.engine import RecommendationEngine
from src.recommender.io import read_json, read_jsonl


FIXTURES = Path("data/fixtures/enrichment/ablation")


class NoSemanticMatch:
    def chunks(self, value):
        return (value,) if value else ()

    def encode(self, texts):
        return np.zeros((len(texts), 2), dtype=np.float32)


@pytest.fixture(scope="module")
def taxonomy():
    return read_json(TAXONOMY)


@pytest.fixture(scope="module")
def phrases(taxonomy):
    return AspectPhrases(taxonomy["tags"])


def _classify(taxonomy, phrases, **sources):
    return build_aspects(
        {"game_id": "test", "synthetic": True}, taxonomy, NoSemanticMatch(), "test",
        {key: {"kind": key, "text": text} for key, text in sources.items()}, phrases=phrases,
    )


def test_review_sentiment_and_negation_stay_on_their_aspects(taxonomy, phrases):
    _, aspects, mentions, tones = _classify(
        taxonomy, phrases,
        reviews="Выбор маршрута не нравится, зато удобна сборка деталей; быстрого темпа нет.",
    )
    by_tag = {row["tag_id"]: row for row in aspects}
    assert by_tag["actions.navigation"]["sentiment"] == "negative"
    assert by_tag["actions.assembly"]["sentiment"] == "positive"
    assert tones["reviews"] == "mixed"
    assert "paces.fast" not in by_tag
    assert mentions["paces.fast"][0]["polarity"] == "denies"


def test_explicit_catalog_denial_retains_review_reports_without_promoting_aspect(taxonomy, phrases):
    features, _, mentions, _ = _classify(
        taxonomy, phrases,
        description="Пошаговый цикл отсутствует.", reviews="Пошаговый цикл понравился.",
    )
    assert "sessions.turn_based" in features["unknowns"]
    assert [(row["kind"], row["polarity"]) for row in mentions["sessions.turn_based"]] == [
        ("description", "denies"), ("reviews", "supports"),
    ]


def test_repeated_description_and_instruction_do_not_add_corroboration(taxonomy, phrases):
    line = "Распределение ресурсов."
    _, aspects, _, _ = _classify(taxonomy, phrases, description=line, how_to_play=line)
    resources, = aspects
    assert resources["tag_id"] == "mechanics.resources"
    assert resources["evidence_strength"] == 0.70
    assert resources["evidence_refs"] == ["description", "how_to_play"]


def test_resolved_platform_tag_is_grounded_and_profile_versions_are_separate(tmp_path):
    output = tmp_path / "grounded"
    changed = update_snapshot(
        output, taxonomy_path=TAXONOMY, encoder_factory=NoSemanticMatch,
        package=FIXTURES / "package.json", aspect_method="grounded",
    )
    rows = {row["game_id"]: row for row in read_jsonl(changed.snapshot / "source_revisions.jsonl")}
    city = rows["ablation-quiet-alley"]
    assert city["feature_version"].startswith("enrichment-v2+")
    assert any(
        item["method"] == "source_tag" for item in city["aspect_mentions"]["spaces.city"]
    )
    with pytest.raises(CatalogError, match="algorithm or model changed"):
        update_snapshot(
            output, taxonomy_path=TAXONOMY, encoder_factory=NoSemanticMatch, aspect_method="minilm",
            package=FIXTURES / "package.json",
        )
    assert (output / "current").resolve() == changed.snapshot


def test_catalog_ml_uses_original_ids_to_resolve_source_tag_titles():
    games = [{
        "game_id": "id", "title": "Карточка", "description": "Уровни",
        "genres": ["puzzles"], "source_tags": ["src-1", "unknown"],
    }]
    dictionary = {"src-1": {"title": "Логика"}}
    projected = catalog_for_ml(games, dictionary)
    features = [{"game_id": "id", "source_tag_titles": {"src-1": "Логика"}}]
    for engine in (
        RecommendationEngine(projected, features),
        RecommendationEngine(projected, features, source_tags={"src-1": "Логика"}),
        RecommendationEngine(projected),
    ):
        assert engine.topics["skills"]["logic"] == {0}
        assert engine.blocks["source_tags"].known.tolist() == [True]
    assert RecommendationEngine(projected, features).blocks["source_tags"].names == ("src-1",)


def test_ablation_requires_a_frozen_digest_and_disjoint_families(taxonomy, tmp_path):
    package = import_source_package(FIXTURES / "package.json")
    games = {row["game_id"]: row for row in package.catalog}
    path = FIXTURES / "labels.json"
    original_hash = sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="frozen SHA-256"):
        load_labels(path, "0" * 64, games, taxonomy)
    data = read_json(path)
    data["games"][-1]["family_id"] = data["games"][0]["family_id"]
    bad = tmp_path / "labels.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="family crosses"):
        load_labels(bad, sha256(bad.read_bytes()).hexdigest(), games, taxonomy)

    report = evaluate(
        FIXTURES / "package.json", TAXONOMY, path, original_hash, NoSemanticMatch,
        reviews_path=FIXTURES / "reviews.json",
    )
    assert report["label_kind"] == "synthetic_fixture"
    for variant in report["variants"].values():
        assert set(variant["splits"]) == {"development"}
        development = variant["splits"]["development"]
        assert tuple(development["source_sets"]) == tuple(SOURCE_SETS)
        assert development["games_with_sources"]["reviews"] == 4
        assert {row["judged_pairs"] for row in development["source_sets"].values()} == {14}


def test_steam_term_counts_are_source_specific_and_have_no_review_payload(taxonomy, tmp_path):
    metadata = tmp_path / "steam.csv"
    metadata.write_text("blurb,rating\nResource management and city building,100\n", encoding="utf-8")
    reviews = tmp_path / "steam_reviews.jsonl"
    reviews.write_text(json.dumps({
        "item_id": "steam:42", "text": "Resource management never felt like resource management.",
        "overall_sentiment": "negative", "review_ref": "REVIEW-REF",
    }) + "\n", encoding="utf-8")
    result = count_terms(
        taxonomy, metadata=metadata, metadata_columns=("blurb",), reviews=reviews, source_ref="test fixture",
    )
    assert result["source_namespace"] == "steam"
    assert result["datasets"]["metadata"]["documents"] == result["datasets"]["reviews"]["documents"] == 1
    assert result["datasets"]["reviews"]["phrases"] == [
        {"tag_id": "mechanics.resources", "phrase": "resource management", "documents": 1},
    ]
    assert "REVIEW-REF" not in repr(result) and "steam:42" not in repr(result)

    ucsd_file = tmp_path / "steam_games.json.gz"
    with gzip.open(ucsd_file, "wt", encoding="utf-8") as file:
        file.write(repr({"tags": ["Fast-Paced", "City Building"], "id": "42"}) + "\n")
    compressed = count_terms(taxonomy, metadata=ucsd_file, metadata_columns=("tags",), source_ref="test fixture")
    assert {row["tag_id"] for row in compressed["datasets"]["metadata"]["phrases"]} == {
        "mechanics.construction", "paces.fast",
    }


def test_real_replay_can_append_the_new_item_after_the_thirty_card_floor(tmp_path):
    exemplar = {
        "title": "Game", "description": "Сопоставление объектов.",
        "how_to_play": "Нужен логический вывод.", "genres": ["puzzles"],
        "launch_url": "https://example.com/play", "source_url": "https://example.com/catalog",
        "synthetic": False, "collected_at": "2026-12-13",
    }
    catalog = [{**exemplar, "game_id": str(i)} for i in range(31)]
    (tmp_path / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    package = tmp_path / "package.json"
    package.write_text(json.dumps({
        "catalog": "catalog.json", "source": {
            "kind": "authorized", "source_url": "https://example.com/catalog",
            "collected_at": "2026-12-13", "permission_ref": "mock-unit-test",
        },
    }), encoding="utf-8")
    output = tmp_path / "replay"
    report = replay(package, "30", output, NoSemanticMatch)
    assert report["separate_initial_upsert"]
    initial, instruction, final = report["stages"]
    assert initial["aspects"] == {"mechanics.matching": .65}
    assert initial["changed_games"] == instruction["changed_games"] == 1
    assert instruction["aspects"]["skills.logic"] == .65
    assert instruction["unrelated_feature_rows_identical"] == 30
    assert initial["feature_version"] != instruction["feature_version"]
    assert final["feature_version"] == instruction["feature_version"]
