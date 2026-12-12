import json
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from src.api.main import create_app


def new_profile(client):
    response = client.post("/api/profiles")
    assert response.status_code == 201
    profile_id = response.json()["profile_id"]
    return profile_id, f"/api/profiles/{profile_id}"


def test_storefront_returns_multiple_independent_feeds(client):
    rows = client.get("/carousels").json()
    assert len(rows) >= 2
    assert len({row["feed_id"] for row in rows}) == len(rows)
    assert all(row["items"] for row in rows)
    assert all(item["game"]["game_id"] == item["game_id"] for row in rows for item in row["items"])


def test_three_profiles_and_restart(app, journal):
    with TestClient(app) as client:
        no_genres, puzzle, racing = (new_profile(client) for _ in range(3))
        assert len({no_genres[0], puzzle[0], racing[0]}) == 3
        assert client.get("/api/catalog").json()["synthetic"] is True
        assert client.put(puzzle[1] + "/genres", json={"genres": ["puzzles"]}).status_code == 200
        assert client.put(racing[1] + "/genres", json={"genres": ["race"]}).status_code == 200
        for (_, profile), expected in zip(
            (no_genres, puzzle, racing), ("dev-007", "dev-001", "dev-005"), strict=True
        ):
            card = client.get(profile + "/next")
            assert card.headers["cache-control"] == "no-store"
            assert card.json()["game_id"] == expected
            assert card.json()["synthetic"] is True

        assert client.post(
            no_genres[1] + "/feedback", json={"game_id": "dev-007", "reaction": "like"}
        ).status_code == 204
        assert client.get(no_genres[1] + "/next").json()["game_id"] == "dev-006"

    with TestClient(app) as client:
        assert client.get(puzzle[1]).json()["genres"] == ["puzzles"]
        assert client.get(puzzle[1] + "/next").json()["game_id"] == "dev-001"
        assert client.get(no_genres[1] + "/next").json()["game_id"] == "dev-006"
        assert [game["game_id"] for game in client.get(no_genres[1] + "/saved").json()] == ["dev-007"]
        assert client.get(racing[1] + "/saved").json() == []
        assert journal(puzzle[0]) == [("impression", "dev-001", None)]


def test_retries_and_concurrent_requests(client, journal):
    profile_id, path = new_profile(client)
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: client.get(path + "/next"), range(8)))
        assert all(response.json()["game_id"] == "dev-007" for response in responses)
        assert all(response.json() == responses[0].json() for response in responses)

        launch = {"game_id": "dev-007", "event_id": "click-1"}
        responses = list(pool.map(lambda _: client.post(path + "/launch", json=launch), range(8)))
        assert all(response.json() == {"launch_url": "/demo?game_id=dev-007"} for response in responses)
        assert client.get(responses[0].json()["launch_url"]).status_code == 200

        feedback = {"game_id": "dev-007", "reaction": "like", "event_id": "vote-1"}
        responses = list(pool.map(lambda _: client.post(path + "/feedback", json=feedback), range(8)))
        assert all(response.status_code == 204 for response in responses)

    assert client.post(path + "/feedback", json={"game_id": "dev-007", "reaction": "like"}).status_code == 204
    assert client.post(path + "/feedback", json={**feedback, "event_id": "click-1"}).status_code == 409
    assert client.post(path + "/feedback", json={**feedback, "reaction": "dislike"}).status_code == 409
    assert client.post(path + "/launch", json={**launch, "event_id": "click-2"}).status_code == 200
    assert len(client.get(path + "/saved").json()) == 1
    assert journal(profile_id) == [
        ("impression", "dev-007", None),
        ("launch", "dev-007", None),
        ("feedback", "dev-007", "like"),
        ("launch", "dev-007", None),
    ]


def test_changed_genres_retire_current_card(client, journal):
    profile_id, path = new_profile(client)
    client.put(path + "/genres", json={"genres": ["puzzles"]}).raise_for_status()
    assert client.get(path + "/next").json()["game_id"] == "dev-001"
    client.put(path + "/genres", json={"genres": ["puzzles", "puzzles"]}).raise_for_status()
    assert client.get(path + "/next").json()["game_id"] == "dev-001"
    client.put(path + "/genres", json={"genres": ["race"]}).raise_for_status()
    assert client.get(path + "/next").json()["game_id"] == "dev-005"
    assert client.post(path + "/feedback", json={"game_id": "dev-001", "reaction": "like"}).status_code == 409
    client.post(path + "/feedback", json={"game_id": "dev-005", "reaction": "dislike"}).raise_for_status()
    assert client.get(path + "/next").json()["game_id"] == "dev-006"
    assert client.get(path + "/saved").json() == []
    assert journal(profile_id) == [
        ("impression", "dev-001", None),
        ("impression", "dev-005", None),
        ("feedback", "dev-005", "dislike"),
        ("impression", "dev-006", None),
    ]


def test_exhaustion_and_full_reset(client, catalog_path, journal):
    profile_id, path = new_profile(client)
    other_id, other = new_profile(client)
    assert client.get(other + "/next").json()["game_id"] == "dev-007"
    client.put(path + "/genres", json={"genres": ["race"]}).raise_for_status()
    expected = {game["game_id"] for game in json.loads(catalog_path.read_text(encoding="utf-8"))}
    seen = set()
    for index in range(len(expected)):
        game_id = client.get(path + "/next").json()["game_id"]
        assert game_id not in seen
        seen.add(game_id)
        if index == 0:
            client.post(path + "/launch", json={"game_id": game_id}).raise_for_status()
        client.post(
            path + "/feedback", json={"game_id": game_id, "reaction": "like" if index == 0 else "dislike"}
        ).raise_for_status()
    assert seen == expected
    assert client.get(path + "/next").json() is None
    assert client.get(path + "/next").json() is None
    assert len(journal(profile_id)) == 2 * len(expected) + 1
    assert len(client.get(path + "/saved").json()) == 1

    assert client.post(path + "/reset").status_code == 204
    assert client.get(path).json() == {"profile_id": profile_id, "genres": [], "started": False}
    assert client.get(path + "/saved").json() == []
    assert journal(profile_id) == []
    assert journal(other_id) == [("impression", "dev-007", None)]
    assert client.get(path + "/next").json()["game_id"] == "dev-007"


def test_missing_data_and_invalid_actions(client, journal):
    assert client.get("/api/profiles/nonexistent/next").status_code == 404
    profile_id, path = new_profile(client)
    assert client.post(path + "/launch", json={"game_id": "dev-007"}).status_code == 409
    assert client.post(path + "/launch", json={"game_id": "unknown"}).status_code == 404
    assert client.post(path + "/feedback", json={"game_id": "dev-007", "reaction": "skip"}).status_code == 422
    assert client.post(path + "/feedback", json={"game_id": "dev-007", "reaction": "like"}).status_code == 409
    assert journal(profile_id) == []


def test_history_is_local_to_profile_and_reset(client):
    _, path = new_profile(client)
    _, other = new_profile(client)
    game = client.get(path + "/next").json()
    game_id = game["game_id"]
    client.post(path + "/launch", json={"game_id": game_id}).raise_for_status()
    client.post(path + "/feedback", json={"game_id": game_id, "reaction": "dislike"}).raise_for_status()
    events = client.get(path + "/events").json()
    assert [row["kind"] for row in events] == ["feedback", "launch", "impression"]
    assert [row["reaction"] for row in events] == ["dislike", None, None]
    assert all(row["game_id"] == game_id and row["title"] == game["title"] for row in events)
    assert all(row["created_at"].endswith("Z") for row in events)
    assert len({row["event_id"] for row in events}) == 3
    assert client.get(other + "/events").json() == []
    assert client.get("/api/profiles/nonexistent/events").status_code == 404
    client.post(path + "/reset").raise_for_status()
    assert client.get(path + "/events").json() == []


def test_empty_catalog(tmp_path, database_path, journal):
    empty = tmp_path / "empty.json"
    empty.write_text("[]")
    with TestClient(create_app(database_path=database_path, catalog_path=empty)) as client:
        profile_id, path = new_profile(client)
        assert client.get("/api/catalog").json()["genres"] == []
        assert client.get(path + "/next").json() is None
        assert client.get(path).json()["started"] is True
        assert journal(profile_id) == []


def test_same_first_card_reacts_differently_to_like_and_dislike(client):
    cards = {}
    for reaction in ("like", "dislike"):
        _, path = new_profile(client)
        client.put(path + "/genres", json={"genres": ["race"]}).raise_for_status()
        first = client.get(path + "/next").json()
        assert first["game_id"] == "dev-005"
        client.post(path + "/feedback", json={"game_id": "dev-005", "reaction": reaction}).raise_for_status()
        cards[reaction] = client.get(path + "/next").json()
        assert client.get(path + "/next").json() == cards[reaction]
        change = cards[reaction]["recommendation"]["change"]
        assert (change["title"], change["scope"], change["reaction"]) == (first["title"], "profile", reaction)
        assert change["position_after"] == 1
    assert cards["like"]["game_id"] == "dev-008"
    assert cards["like"]["recommendation"]["change"]["position_before"] == 2
    assert {"label": "Семантика", "direction": "up"} in cards["like"]["recommendation"]["change"]["signals"]
    assert cards["dislike"]["game_id"] == "dev-006"
    assert {"label": "Семантика", "direction": "down"} in cards["dislike"]["recommendation"]["change"]["signals"]
