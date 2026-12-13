import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from scripts.verify_stage7_snapshot import smoke
from src.api.artifacts import BUNDLED_ARTIFACTS
from src.api.main import create_app
from src.api.release_snapshot import load_release_snapshot, sha256
from src.enrichment.pipeline import update_snapshot
from src.recommender.io import read_json, read_jsonl, write_jsonl

from test_carousel_product import choice, create, fetch, send, session
from test_game_enrichment import FixtureEncoder

TAXONOMY = BUNDLED_ARTIFACTS / "taxonomy.json"
ANALYTICS = "/api/research/carousel-analytics"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def publish_snapshot(tmp_path):
    """Use the actual publisher, with local test records and a deterministic test encoder."""
    catalog = []
    for index in range(32):
        game_id = f"contract-test-{index}"
        puzzle = index % 2 == 0
        url = f"https://example.org/stage7-contract-test/{index}"
        catalog.append({
            "game_id": game_id, "title": f"Тестовая запись {index}",
            "description": ("Логическая задача. Сопоставляйте улики." if puzzle
                            else "Нажимайте вовремя и реагируйте на повороте."),
            "genres": ["puzzles" if puzzle else "race"], "launch_url": url, "source_url": url,
            "source_tags": ["11" if puzzle else "12"],
            "collected_at": "2026-12-13", "synthetic": False,
        })

    def publish(*, changed=False):
        rows = list(catalog)
        if changed:
            rows[0] = {**rows[0], "how_to_play": "Ставьте на паузу. Продолжайте с сохранения."}
            rows.append({**rows[0], "game_id": "contract-test-new", "title": "Новая тестовая запись",
                         "launch_url": "https://example.org/stage7-contract-test/new"})
        delivery = write_json(tmp_path / "package.json", {
            "schema_version": 1, "catalog": "catalog.json", "source_tags": "tags.json",
            "source": {"kind": "authorized", "source_url": "https://example.org/stage7-contract-test",
                       "collected_at": "2026-12-13", "permission_ref": "local fixture only"},
        })
        write_json(tmp_path / "catalog.json", rows)
        write_json(tmp_path / "tags.json", [
            {"tag_id": "11", "title": "Логика", "source_url": "https://example.org/stage7-contract-test/tag/11"},
            {"tag_id": "12", "title": "Реакция", "source_url": "https://example.org/stage7-contract-test/tag/12"},
        ])
        return update_snapshot(
            tmp_path / "published", taxonomy_path=TAXONOMY, encoder_factory=FixtureEncoder, package=delivery,
        ).snapshot

    return publish


def test_verifies_published_generation_and_runs_actual_api_smoke(publish_snapshot):
    directory = publish_snapshot()
    expected = sha256(directory / "manifest.json")
    snapshot = load_release_snapshot(directory, expected_sha=expected)
    assert snapshot.snapshot_id == directory.name
    assert snapshot.coverage["games"] == snapshot.coverage["semantic_rows"] == 32
    assert snapshot.coverage["genres"] == {"puzzles": 16, "race": 16}
    assert snapshot.coverage["embedding_dimensions"] == 4
    profiles, launch_games = smoke(snapshot)
    assert [row["genre"] for row in profiles] == [None, "puzzles", "race"]
    assert len(launch_games) == 3
    assert all(url["launch_url"].startswith("https://example.org/") for url in launch_games)


def test_manifest_pin_and_content_checks_reject_mixed_generation(publish_snapshot):
    initial = publish_snapshot()
    updated = publish_snapshot(changed=True)
    with pytest.raises(ValueError, match="SHA-256 манифеста"):
        load_release_snapshot(updated, expected_sha=sha256(initial / "manifest.json"))
    evidence = initial / "game_evidence.jsonl"
    evidence.write_bytes((updated / evidence.name).read_bytes())
    with pytest.raises(ValueError, match="Контрольная сумма .*game_evidence.jsonl"):
        load_release_snapshot(initial)


def test_resealed_manifest_cannot_hide_a_missing_feature(publish_snapshot):
    directory = publish_snapshot()
    features = directory / "game_features.jsonl"
    write_jsonl(features, read_jsonl(features)[1:])
    manifest_path = directory / "manifest.json"
    manifest = read_json(manifest_path)
    manifest["sha256"][features.name] = sha256(features)
    write_json(manifest_path, manifest)
    with pytest.raises(ValueError, match="game_features.jsonl должен покрывать все игры"):
        load_release_snapshot(directory)


def test_pinned_rollover_retains_profile_and_audits_catalog_source(publish_snapshot, monkeypatch, database_path):
    original = publish_snapshot()

    def pin(directory):
        monkeypatch.setenv("RECO_SNAPSHOT_PATH", str(original.parent.parent / "current"))
        monkeypatch.setenv("RECO_SNAPSHOT_MANIFEST_SHA256", sha256(directory / "manifest.json"))

    with TestClient(create_app(database_path=database_path)) as demo:
        profile = create(demo)
        active = session(demo, profile)
        layout = fetch(demo, profile, "/carousels", active)
        assert send(demo, profile, "game_impression", active, **choice(layout)).is_success

    pin(original)
    with TestClient(create_app(database_path=database_path)) as app:
        profile = create(app, ("race",))
        active = session(app, profile)
        layout = fetch(app, profile, "/carousels", active)
        assert layout["snapshot_id"] == original.name
        source_block = app.app.state.product.modes.engine.blocks["source_tags"]
        assert source_block.known.sum() == 32
        assert source_block.titles == {"11": "Логика", "12": "Реакция"}
        selected = choice(layout)
        assert send(app, profile, "game_impression", active, **selected).is_success
        assert send(app, profile, "feedback", active, reaction="like", **selected).is_success

        # The synthetic enrichment replay still works while the product serves the other catalog.
        replay = app.get("/api/research/enrichment-demo").json()
        assert replay["synthetic"]
        assert [row["stage"] for row in replay["snapshots"]] == ["description", "final"]
        assert all(game["game_id"] == "enrich-beacon-archive" for row in replay["snapshots"] for game in row["games"])

        updated = publish_snapshot(changed=True)
        assert app.get("/api/catalog").json()["snapshot_id"] == original.name

    pin(updated)
    with TestClient(create_app(database_path=database_path)) as app:
        assert app.get("/api/catalog").json()["snapshot_id"] == updated.name
        assert app.get(profile).json()["genres"] == ["race"]
        assert selected["game"] in {game["game_id"] for game in app.get(profile + "/saved").json()}
        assert send(app, profile, "launch", active, **selected).status_code == 409
        fresh = fetch(app, profile, "/carousels", active)
        assert fresh["snapshot_id"] == updated.name
        assert send(app, profile, "game_impression", active, **choice(fresh)).is_success
        research = fetch(app, profile, "/carousel-research", active)
        assert "contract-test-new" in research["games"]
        old_evidence = load_release_snapshot(original).evidence
        evidence = {row["game_id"]: row for row in research["evidence"]}
        assert evidence["contract-test-0"]["feature_version"] != old_evidence["contract-test-0"]["feature_version"]
        assert evidence["contract-test-1"]["feature_version"] == old_evidence["contract-test-1"]["feature_version"]

        synthetic = app.get(ANALYTICS, params={"catalog": "synthetic"}).json()
        assert synthetic["counts"] == {"game_impression": 1}
        rows = app.get(ANALYTICS + "/export", params={"catalog": "real", "format": "json"}).json()
        assert {row["snapshot_id"] for row in rows} == {original.name, updated.name}
        assert all(not row["synthetic"] and not row["simulated"] for row in rows)


def test_existing_event_journal_is_migrated_without_losing_impressions(client, database_path):
    path = create(client)
    active = session(client, path)
    layout = fetch(client, path, "/carousels", active)
    assert send(client, path, "game_impression", active, **choice(layout)).is_success
    with sqlite3.connect(database_path) as db:
        db.execute("ALTER TABLE carousel_events DROP COLUMN snapshot_id")
    with TestClient(create_app(database_path=database_path)) as upgraded:
        events = upgraded.get(ANALYTICS + "/export?format=json").json()
        assert len(events) == 1
        assert events[0]["event_type"] == "game_impression"
        assert events[0]["snapshot_id"] is None
