import pytest


def test_research_reads_live_rank_contributions_and_never_adds_impressions(client, journal):
    profile_id = client.post("/api/profiles").json()["profile_id"]
    path = "/api/profiles/" + profile_id
    client.put(path + "/genres", json={"genres": ["race"]}).raise_for_status()
    first = client.get(path + "/next").json()
    assert first["game_id"] == "dev-005"
    client.post(path + "/feedback", json={"game_id": first["game_id"], "reaction": "like"}).raise_for_status()
    second = client.get(path + "/next").json()
    assert second["game_id"] == "dev-008"
    events = journal(profile_id)

    report = client.get(path + "/research").json()
    assert report == client.get(path + "/research").json()
    assert journal(profile_id) == events
    assert report["coverage"]["semantic"] == report["coverage"]["source_tags"] == 32
    assert report["coverage"]["taxonomy"] == 25
    assert report["profile"] == {"genres": ["race"], "likes": ["Ветряная трасса"], "dislikes": []}
    assert report["feedback"] == {"title": "Ветряная трасса", "reaction": "like", "temporary": False}
    assert report["excluded_count"] == 2
    semantic = next(s for s in report["interests"] if s["block"] == "semantic")
    assert semantic["before_strength"] == 0 < semantic["strength"]
    game = next(game for game in report["ranked"] if game["game_id"] == "dev-014")
    assert (game["before_position"], game["position"], game["without_taxonomy_position"]) == (12, 3, 6)
    assert game["score"] == pytest.approx(sum(part["value"] for part in game["contributions"]))
    assert {"semantic", "events"} <= {part["block"] for part in game["contributions"]}
    arcade = next(item for item in report["ranked"] if item["game_id"] == "dev-022")
    assert any(part["block"] == "source_tags" and part["feature"]["id"] == "ветер" for part in arcade["contributions"])
    assert report["cross_genre"][0]["game_id"] == "dev-014"
    assert all(item["game_id"] not in {"dev-005", "dev-008"} for item in report["ranked"] + report["cross_genre"])

    client.post(path + "/feedback", json={"game_id": second["game_id"], "reaction": "dislike"}).raise_for_status()
    revised = client.get(path + "/research").json()
    assert revised["feedback"]["reaction"] == "dislike"
    assert revised["profile"]["dislikes"] == ["Лазурный поворот"]
    assert any(block["before_features"] != block["features"] for block in revised["interests"])


def test_research_session_snapshot_and_reset(client):
    path = "/api/profiles/" + client.post("/api/profiles").json()["profile_id"]
    client.put(path + "/genres", json={"genres": ["role"]}).raise_for_status()
    first = client.get(path + "/next").json()
    client.post(path + "/feedback", json={"game_id": first["game_id"], "reaction": "like"}).raise_for_status()
    client.put(
        path + "/mode", json={"kind": "explore", "filters": {"genre": "casual"}, "time_minutes": 5}
    ).raise_for_status()
    bridge = client.get(path + "/next").json()
    client.post(path + "/feedback", json={"game_id": bridge["game_id"], "reaction": "like"}).raise_for_status()
    report = client.get(path + "/research").json()
    assert report["profile"]["likes"] == [first["title"]]
    assert report["session"]["likes"] == [bridge["title"]]
    assert report["feedback"]["temporary"] is True
    assert any(entry["block"].startswith("session.") and entry["strength"] for entry in report["interests"])
    assert bridge["session_minutes"] is None and bridge["unknown_characteristics"]

    client.put(path + "/mode", json={"kind": "general"}).raise_for_status()
    report = client.get(path + "/research").json()
    assert report["session"]["likes"] == []
    assert report["profile"]["likes"] == [first["title"]]
    assert [game["game_id"] for game in client.get(path + "/saved").json()] == [bridge["game_id"], first["game_id"]]
    client.post(path + "/reset").raise_for_status()
    report = client.get(path + "/research").json()
    assert report["excluded_count"] == 0 and report["feedback"] is None
    assert not any(report["profile"].values()) and not any(report["session"].values())
