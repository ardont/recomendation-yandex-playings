import pytest
from fastapi.testclient import TestClient

from src.api.catalog import PROCESSED


@pytest.fixture
def catalog_path():
    return PROCESSED / "catalog.json"


def new_profile(client, genres):
    profile = client.post("/api/profiles").json()
    path = "/api/profiles/" + profile["profile_id"]
    client.put(path + "/genres", json={"genres": genres}).raise_for_status()
    return path


@pytest.mark.parametrize(
    ("kind", "filters", "required_tags"),
    [
        ("mechanics", {"mechanics": "timing"}, {"тайминг"}),
        ("skills", {"skills": "accuracy"}, {"точность"}),
        ("spaces", {"spaces": "space"}, {"космос"}),
        ("context", {"goal": "collect", "mood": "calm"}, {"коллекционирование", "сад"}),
    ],
)
def test_modes_rank_by_requested_tags(client, kind, filters, required_tags):
    path = new_profile(client, ["puzzles"])
    first = client.get(path + "/next").json()
    selection = {"kind": kind, "filters": filters}
    assert client.put(path + "/mode", json=selection).status_code == 204
    card = client.get(path + "/next").json()
    assert card["game_id"] != first["game_id"]
    assert required_tags <= set(card["source_tags"])
    assert client.get(path + "/mode").json()["selection"] == selection
    assert client.put(path + "/mode", json=selection).status_code == 204
    assert client.get(path + "/next").json()["game_id"] == card["game_id"]
    assert [event["kind"] for event in client.get(path + "/events").json()] == [
        "impression", "impression",
    ]


def test_exploration_bridges_mechanics_and_keeps_regular_interests(client, monkeypatch):
    path = new_profile(client, ["strategy"])
    first = client.get(path + "/next").json()
    assert first["game_id"] == "dev-009"
    client.post(path + "/feedback", json={"game_id": first["game_id"], "reaction": "like"}).raise_for_status()
    available = {option["value"] for option in client.get(path + "/mode").json()["options"]["genre"]}
    assert "role" in available
    assert "strategy" not in available
    assert client.put(
        path + "/mode", json={"kind": "explore", "filters": {"genre": "strategy"}}
    ).status_code == 422
    assert client.put(
        path + "/mode", json={"kind": "explore", "filters": {"genre": "role"}}
    ).status_code == 204
    bridge = client.get(path + "/next").json()
    assert bridge["game_id"] == "dev-027"
    assert "ресурсы" in bridge["source_tags"] and "role" in bridge["genres"]
    client.post(path + "/feedback", json={"game_id": bridge["game_id"], "reaction": "like"}).raise_for_status()
    other = client.get(path + "/next").json()
    client.post(path + "/feedback", json={"game_id": other["game_id"], "reaction": "dislike"}).raise_for_status()

    ranker = client.app.state.product.ranker
    rank = ranker.rank
    calls = []

    def track(profile, excluded_ids, limit):
        calls.append((profile, excluded_ids, limit))
        return rank(profile, excluded_ids, limit)

    monkeypatch.setattr(ranker, "rank", track)
    client.put(path + "/mode", json={"kind": "general"}).raise_for_status()
    assert client.get(path + "/next").json()["game_id"] not in {
        first["game_id"], bridge["game_id"], other["game_id"],
    }
    assert calls == [
        (
            {"genres": ["strategy"], "likes": [first["game_id"]], "dislikes": []},
            {first["game_id"], bridge["game_id"], other["game_id"]},
            1,
        )
    ]
    assert [game["game_id"] for game in client.get(path + "/saved").json()] == [
        bridge["game_id"], first["game_id"],
    ]
    available = {option["value"] for option in client.get(path + "/mode").json()["options"]["genre"]}
    assert "role" not in available


def test_mode_persists_and_reacts_within_its_session(app):
    timing = {"kind": "mechanics", "filters": {"mechanics": "timing"}}
    with TestClient(app) as client:
        path = new_profile(client, [])
        client.put(path + "/mode", json=timing).raise_for_status()
        assert client.get(path + "/next").json()["game_id"] == "dev-005"
        client.post(path + "/feedback", json={"game_id": "dev-005", "reaction": "dislike"}).raise_for_status()
        assert client.get(path + "/next").json()["game_id"] == "dev-016"

    with TestClient(app) as client:
        assert client.get(path + "/mode").json()["selection"] == timing
        assert client.get(path + "/next").json()["game_id"] == "dev-016"
        client.post(path + "/reset").raise_for_status()
        assert client.get(path + "/mode").json()["selection"] == {"kind": "general", "filters": {}}
        assert client.get(path + "/events").json() == []
        assert client.get(path + "/next").json()["game_id"] == "dev-007"


def test_exhausted_mode_returns_to_general(client):
    path = new_profile(client, ["puzzles"])
    start = client.get(path + "/next").json()
    assert client.put(path + "/mode", json={"kind": "context"}).status_code == 422
    assert client.get(path + "/next").json() == start
    client.put(path + "/mode", json={"kind": "skills", "filters": {"skills": "memory"}}).raise_for_status()
    assert client.get(path + "/next").json()["game_id"] == "dev-020"
    client.post(path + "/feedback", json={"game_id": "dev-020", "reaction": "dislike"}).raise_for_status()
    assert client.get(path + "/next").json() is None
    client.put(path + "/mode", json={"kind": "general"}).raise_for_status()
    assert client.get(path + "/next").json()["game_id"] not in {start["game_id"], "dev-020"}
