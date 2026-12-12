import json

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app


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
def test_modes_rank_by_requested_tags(client, monkeypatch, kind, filters, required_tags):
    path = new_profile(client, ["puzzles"])
    first = client.get(path + "/next").json()
    selection = {"kind": kind, "filters": filters}
    engine = client.app.state.product.modes.engine
    calls = []
    rank = engine.rank_details

    def track(*args, **kwargs):
        called = rank(*args, **kwargs)
        calls.append(called)
        return called

    monkeypatch.setattr(engine, "rank_details", track)
    assert client.put(path + "/mode", json=selection).status_code == 204
    card = client.get(path + "/next").json()
    assert card["game_id"] != first["game_id"]
    assert required_tags <= set(card["source_tags"])
    assert len(calls) == 1 and card["game_id"] in {item["game_id"] for item in calls[0]}
    assert client.get(path + "/mode").json()["selection"] == selection
    assert client.put(path + "/mode", json=selection).status_code == 204
    assert client.get(path + "/next").json()["game_id"] == card["game_id"]
    assert [event["kind"] for event in client.get(path + "/events").json()] == [
        "impression", "impression",
    ]


def test_exploration_bridges_mechanics_and_keeps_regular_interests(client, monkeypatch):
    path = new_profile(client, ["role"])
    first = client.get(path + "/next").json()
    assert first["game_id"] == "dev-025"
    client.post(path + "/feedback", json={"game_id": first["game_id"], "reaction": "like"}).raise_for_status()
    available = {option["value"] for option in client.get(path + "/mode").json()["options"]["genre"]}
    assert "casual" in available
    assert "role" not in available
    assert client.put(
        path + "/mode", json={"kind": "explore", "filters": {"genre": "role"}}
    ).status_code == 422
    assert client.put(
        path + "/mode", json={"kind": "explore", "filters": {"genre": "casual"}}
    ).status_code == 204
    bridge = client.get(path + "/next").json()
    assert bridge["game_id"] == "dev-031"
    assert "casual" in bridge["genres"]
    assert {"label": "Крафт по рецептам", "direction": "up"} in bridge["recommendation"]["mechanics"]
    client.post(path + "/feedback", json={"game_id": bridge["game_id"], "reaction": "like"}).raise_for_status()
    other = client.get(path + "/next").json()
    client.post(path + "/feedback", json={"game_id": other["game_id"], "reaction": "dislike"}).raise_for_status()

    engine = client.app.state.product.modes.engine
    rank = engine.rank_details
    calls = []

    def track(profile, excluded_ids, **kwargs):
        calls.append((profile, excluded_ids, kwargs["session"]))
        return rank(profile, excluded_ids, **kwargs)

    monkeypatch.setattr(engine, "rank_details", track)
    client.put(path + "/mode", json={"kind": "general"}).raise_for_status()
    assert client.get(path + "/next").json()["game_id"] not in {
        first["game_id"], bridge["game_id"], other["game_id"],
    }
    assert calls == [
        (
            {"genres": ["role"], "likes": [first["game_id"]], "dislikes": []},
            {first["game_id"], bridge["game_id"], other["game_id"]},
            None,
        )
    ]
    assert [game["game_id"] for game in client.get(path + "/saved").json()] == [
        bridge["game_id"], first["game_id"],
    ]
    available = {option["value"] for option in client.get(path + "/mode").json()["options"]["genre"]}
    assert "casual" not in available


def test_mode_persists_and_reacts_within_its_session(app):
    timing = {"kind": "mechanics", "filters": {"mechanics": "timing"}}
    with TestClient(app) as client:
        path = new_profile(client, [])
        client.put(path + "/mode", json=timing).raise_for_status()
        first = client.get(path + "/next").json()
        assert first["game_id"] == "dev-005"
        client.post(path + "/feedback", json={"game_id": first["game_id"], "reaction": "dislike"}).raise_for_status()
        card = client.get(path + "/next").json()
        assert card["game_id"] != first["game_id"] and "тайминг" in card["source_tags"]
        assert card["recommendation"]["change"]["scope"] == "session"

    with TestClient(app) as client:
        assert client.get(path + "/mode").json()["selection"] == timing
        assert client.get(path + "/next").json() == card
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


def test_time_budget_prefers_known_fits_and_preserves_unknowns(database_path, tmp_path):
    catalog = tmp_path / "timed.json"
    catalog.write_text(json.dumps([
        {"game_id": name, "title": name, "description": "Sort tiles", "genres": ["puzzles"],
         "launch_url": "https://games.example/" + name, "session_minutes": duration}
        for name, duration in (("unknown", None), ("long", 21), ("medium", 13), ("short", 5))
    ]))
    with TestClient(create_app(database_path=database_path, catalog_path=catalog)) as client:
        path = new_profile(client, [])
        assert client.put(path + "/mode", json={"time_minutes": 10}).status_code == 422
        client.put(path + "/mode", json={"time_minutes": 5}).raise_for_status()
        research = client.get(path + "/research").json()
        assert [game["game_id"] for game in research["cross_genre"]] == ["short", "unknown"]
        first = client.get(path + "/next").json()
        assert first["game_id"] == "short" and first["session_minutes"] == 5
        assert "Указанная длительность укладывается в выбранное время." in first["recommendation"]["reasons"]
        client.post(path + "/feedback", json={"game_id": "short", "reaction": "like"}).raise_for_status()
        client.put(path + "/mode", json={"time_minutes": 15}).raise_for_status()
        second = client.get(path + "/next").json()
        assert second["game_id"] == "medium"
        assert second["recommendation"]["change"]["scope"] == "session"
        assert any(signal["label"].endswith("в сессии") for signal in second["recommendation"]["change"]["signals"])
        client.post(path + "/feedback", json={"game_id": "medium", "reaction": "dislike"}).raise_for_status()
        unknown = client.get(path + "/next").json()
        assert unknown["game_id"] == "unknown" and unknown["session_minutes"] is None
        client.put(path + "/mode", json={"time_minutes": 30}).raise_for_status()
        assert client.get(path + "/next").json()["game_id"] == "long"
        client.put(path + "/mode", json={"kind": "general"}).raise_for_status()
        assert client.get(path + "/mode").json()["selection"] == {"kind": "general", "filters": {}}
        client.post(path + "/reset").raise_for_status()
        assert client.get(path + "/events").json() == []
