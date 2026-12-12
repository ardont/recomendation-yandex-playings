import json

import pytest

from src.api.catalog import ROOT
from src.api.main import BENCHMARK_SNAPSHOT


def test_snapshot_contains_published_results(client):
    response = client.get("/api/research/benchmarks")
    assert response.status_code == 200
    assert response.content == BENCHMARK_SNAPSHOT.read_bytes()
    snapshot = response.json()
    assert snapshot["schema_version"] == 1
    assert snapshot["synthetic"] and snapshot["simulated_reactions"]

    original = json.loads((ROOT / "data/experiments/stage3/ranking_results.json").read_bytes())
    models = {
        row["model"]: row for row in original["aggregate_results"]
        if row["split"] == "holdout" and row["reactions"] == 5
    }
    assert [row["model"] for row in snapshot["stage3"]["models"]] == list(models)
    for row in snapshot["stage3"]["models"]:
        assert all(value == models[row["model"]][key] for key, value in row.items())
    transition = snapshot["stage3"]["transition"]
    assert transition["anchor"]["game_id"] == "dev-005" and transition["reaction"] == "like"
    assert transition["recommendation"]["game_id"] == "dev-022"
    assert (transition["before"]["rank"], transition["after"]["rank"]) == (7, 4)
    parts = transition["after"]["contributions"]
    assert parts[1]["feature"]["id"] == "ветер"
    assert sum(part["value"] for part in parts) == pytest.approx(transition["after"]["score"])

    base, extended = snapshot["stage4"]
    assert (base["game_count"], base["profile_count"]) == (32, 3)
    assert (extended["game_count"], extended["profile_count"]) == (120, 8)
    assert extended["checkpoints"] == [1, 3, 5, 10]
    diversity = next(row for row in extended["learning_speed"] if row["policy"] == "diversity")
    assert diversity["mean_ndcg_first_10"] == pytest.approx(0.7985609451445808)
    traces = extended["replay"]["deduction"]
    assert extended["replay_seed"] == 11
    assert {key: (rows[1]["query_game"], rows[1]["reaction"]) for key, rows in traces.items()} == {
        "diversity": ("ext-017", "like"), "uncertainty": ("ext-085", "dislike"),
    }
    assert traces["uncertainty"][1]["selection"]["committee"]["genres"] == 1
    assert snapshot["taxonomy"]["locked_stage3_holdout"]["variants"]["lexical_hybrid"]["recall"] == pytest.approx(31 / 41)


def test_reading_benchmark_keeps_the_current_card_and_profile(client, journal):
    profile_id = client.post("/api/profiles").json()["profile_id"]
    path = "/api/profiles/" + profile_id
    client.put(path + "/genres", json={"genres": ["race"]}).raise_for_status()
    card = client.get(path + "/next").json()
    state = client.get(path + "/mode").json()
    events = journal(profile_id)
    assert client.get("/research/benchmarks").status_code == 200
    assert client.get("/api/research/benchmarks").status_code == 200
    assert client.get(path + "/next").json() == card
    assert client.get(path + "/mode").json() == state
    assert journal(profile_id) == events
