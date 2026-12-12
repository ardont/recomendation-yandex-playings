import json

import pytest
from fastapi.testclient import TestClient

from src.api.artifacts import BUNDLED_ARTIFACTS, load_artifacts
from src.api.catalog import Catalog
from src.api.main import create_app
from src.recommender.engine import TAXONOMY_BLOCKS, RecommendationEngine


def test_bundled_artifacts_cover_shared_catalog(catalog_path):
    catalog = Catalog(catalog_path)
    artifacts = load_artifacts(catalog)
    assert len(artifacts.rows) == len(catalog.games) == 32
    assert {row.game_id for row in artifacts.rows} == set(catalog.games)
    assert len(artifacts.tags) == 31
    assert sum(bool(row.scores) for row in artifacts.rows) == 25
    assert {len(row.semantic_embedding) for row in artifacts.rows} == {384}
    assert all("MiniLM" in row.semantic_model_version for row in artifacts.rows)
    assert all(set(row.source_tag_titles) == set(catalog.games[row.game_id].source_tags) for row in artifacts.rows)


def test_fallback_uses_actual_tfidf_and_genres(database_path, tmp_path, monkeypatch):
    monkeypatch.setenv("RECO_FEATURES_PATH", str(tmp_path / "missing.jsonl"))
    with TestClient(create_app(database_path=database_path)) as client:
        engine = client.app.state.product.modes.engine
        assert isinstance(engine, RecommendationEngine)
        assert not engine.blocks["semantic"].known.any()
        assert not engine.blocks["legacy_taxonomy"].known.any()
        path = "/api/profiles/" + client.post("/api/profiles").json()["profile_id"]
        client.put(path + "/genres", json={"genres": ["race"]}).raise_for_status()
        first = client.get(path + "/next").json()
        client.post(path + "/feedback", json={"game_id": first["game_id"], "reaction": "like"}).raise_for_status()
        card = client.get(path + "/next").json()
        ranked = engine.rank({"genres": ["race"], "likes": [first["game_id"]], "dislikes": []}, {first["game_id"]})
        assert card["game_id"] == ranked[0]["game_id"]
        assert any("TF-IDF" in reason for reason in ranked[0]["reasons"])
        assert card["recommendation"]["change"]["signals"] == [{"label": "Текст (TF-IDF)", "direction": "up"}]
        assert card["unknown_characteristics"] is None
        debug = client.get(path + "/research").json()
        assert debug["coverage"]["semantic"] == 0
        assert {item["block"] for item in debug["interests"]} == {"tfidf", "genres"}
        client.put(path + "/mode", json={"kind": "mechanics", "filters": {"mechanics": "timing"}}).raise_for_status()
        assert "тайминг" in client.get(path + "/next").json()["source_tags"]
        debug = client.get(path + "/research").json()
        assert {item["block"].removeprefix("session.") for item in debug["interests"]} == {"tfidf", "genres"}


@pytest.mark.parametrize(
    "change, error",
    [
        ({"game_id": "foreign-id"}, "game_id вне каталога"),
        ({"taxonomy_version": "other"}, "версия признаков"),
        ({"scores": {"unknown-tag": 0.9}}, "неизвестные характеристики"),
    ],
)
def test_mismatched_artifacts_rejected(catalog_path, tmp_path, change, error):
    catalog = Catalog(catalog_path)
    source = BUNDLED_ARTIFACTS / "game_features.jsonl"
    row = json.loads(source.read_text(encoding="utf-8").splitlines()[1])
    features = tmp_path / "features.jsonl"
    features.write_text(json.dumps(row | change), encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        load_artifacts(catalog, features, BUNDLED_ARTIFACTS / "taxonomy.json")


def test_partial_features_and_external_launch(database_path, tmp_path, monkeypatch):
    catalog = [
        {"game_id": "a", "title": "A", "description": "Matching tiles", "genres": ["puzzles"],
         "launch_url": "https://games.example/a"},
        {"game_id": "b", "title": "B", "description": "Matching tiles", "genres": ["puzzles"],
         "launch_url": "https://games.example/b"},
    ]
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog))
    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_text(json.dumps({
        "version": "test", "tags": [{"id": "mechanics.matching", "label": "Matching", "group": "mechanics"}],
    }))
    features = tmp_path / "game_features.jsonl"
    features.write_text(json.dumps({
        "game_id": "a", "taxonomy_version": "test", "model_version": "test",
        "scores": {"mechanics.matching": 0.8}, "unknowns": [],
    }))
    monkeypatch.setenv("RECO_CATALOG_PATH", str(path))
    monkeypatch.setenv("RECO_FEATURES_PATH", str(features))
    monkeypatch.setenv("RECO_TAXONOMY_PATH", str(taxonomy))
    with TestClient(create_app(database_path=database_path)) as client:
        assert client.get("/api/catalog").json()["synthetic"] is False
        profile = "/api/profiles/" + client.post("/api/profiles").json()["profile_id"]
        first = client.get(profile + "/next").json()
        assert first["game_id"] == "a"
        assert client.post(profile + "/launch", json={"game_id": "a"}).json() == {
            "launch_url": "https://games.example/a",
        }
        client.post(profile + "/feedback", json={"game_id": "a", "reaction": "like"}).raise_for_status()
        second = client.get(profile + "/next").json()
        assert second["game_id"] == "b"
        engine = client.app.state.product.modes.engine
        scored = engine.rank_details({"genres": [], "likes": ["a"], "dislikes": []}, {"a"})[0]
        assert {part["block"] for part in scored["contributions"]} == {"tfidf", "genres"}
        assert all(part["value"] > 0 for part in scored["contributions"])


def test_detailed_feature_contributions_add_up(catalog_path):
    catalog = Catalog(catalog_path)
    artifacts = load_artifacts(catalog)
    engine = RecommendationEngine(catalog.rows, artifacts.engine_rows())
    profile = {"genres": ["role"], "likes": ["dev-025"], "dislikes": []}
    excluded = set(catalog.games) - {"dev-031"}
    plain, = engine.rank(profile, excluded)
    detailed, = engine.rank_details(profile, excluded)
    assert plain == {key: detailed[key] for key in plain}
    parts = {part["block"]: part for part in detailed["contributions"]}
    assert detailed["score"] == pytest.approx(sum(part["value"] for part in parts.values()))
    assert {"semantic", "mechanics"} <= parts.keys()
    assert parts["mechanics"]["feature"]["id"] == "mechanics.crafting"
    assert parts["mechanics"]["feature"]["value"] > 0
    ablated, = engine.rank_details(profile, excluded, include_taxonomy=False)
    assert {
        part["block"] for part in ablated["contributions"]
    } == parts.keys() - TAXONOMY_BLOCKS
    assert detailed["score"] > ablated["score"]


def test_mode_uses_model_tag_beyond_catalog_tags(client):
    path = "/api/profiles/" + client.post("/api/profiles").json()["profile_id"]
    client.put(path + "/genres", json={"genres": ["strategy"]}).raise_for_status()
    client.put(path + "/mode", json={"kind": "spaces", "filters": {"spaces": "garden"}}).raise_for_status()
    game = client.get(path + "/next").json()
    assert game["game_id"] == "dev-011" and "сад" not in game["source_tags"]
    assert "Подходит по выбору «Сад»." in game["recommendation"]["reasons"]
    assert "Сад и участок" not in game["unknown_characteristics"]
