import sqlite3
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app


def create(client, genres=()):
    profile = client.post("/api/profiles").json()["profile_id"]
    path = f"/api/profiles/{profile}"
    if genres:
        assert client.put(path + "/genres", json={"genres": list(genres)}).status_code == 200
    return path


def session(client, path, context=None, channel="main"):
    return client.post(path + "/carousel-session", json={"context": context, "channel": channel}).json()


def fetch(client, path, route, saved_session):
    response = client.get(path + route, params={"session_id": saved_session["session_id"]})
    response.raise_for_status()
    return response.json()


def send(client, path, kind, saved_session, *, layout=None, feed=None, game=None, event_id=None, **extra):
    return client.post(path + "/events", json={
        "session_id": saved_session["session_id"], "event_type": kind, "event_id": event_id or str(uuid4()),
        "feed_id": feed, "game_id": game, "layout_token": layout["layout_token"] if layout else None, **extra,
    })


def rows(database):
    with sqlite3.connect(database) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM carousel_events ORDER BY sequence")]


def fingerprint(data):
    return [(row["feed_id"], [item["game_id"] for item in row["items"]]) for row in data["carousels"]]


def choice(data):
    row = data["carousels"][0]
    return {"layout": data, "feed": row["feed_id"], "game": row["items"][0]["game_id"]}


def test_three_profiles_and_actual_reordering(client, database_path):
    arrangements = []
    for genres in [(), ("puzzles",), ("race",)]:
        path = create(client, genres)
        current = session(client, path)
        data = fetch(client, path, "/carousels", current)
        assert 4 <= len(data["carousels"]) <= 6
        assert data["synthetic"]
        assert all(1 <= len(feed["items"]) <= 5 for feed in data["carousels"])
        assert fingerprint(fetch(client, path, "/carousels", current)) == fingerprint(data)
        arrangements.append(fingerprint(data))
    assert arrangements[0] != arrangements[1] != arrangements[2]
    assert not rows(database_path), "GET never creates visibility events"
    # Check row and item ordering with the same decision pool in the counterfactual.
    found = False
    for genre in [(), ("puzzles",), ("race",)]:
        path = create(client, genre)
        current = session(client, path)
        data = fetch(client, path, "/carousels", current)
        seen = set()
        for row in data["carousels"]:
            for item in row["items"]:
                if item["game_id"] in seen:
                    continue
                seen.add(item["game_id"])
                reaction = send(client, path, "feedback", current, layout=data, feed=row["feed_id"],
                                game=item["game_id"], reaction="like").json()
                comparison = fetch(client, path, "/carousel-research", current)
                before, after = comparison["before"], comparison["after"]
                order_changed = [row["feed_id"] for row in before] != [row["feed_id"] for row in after]
                previous = {row["feed_id"]: row for row in before}
                item_changed = any(
                    [item["game_id"] for item in row["items"]] !=
                    [item["game_id"] for item in previous[row["feed_id"]]["items"]]
                    for row in after if row["feed_id"] in previous
                )
                assert send(client, path, "undo", current, parent_event_id=reaction["event_id"]).is_success
                if order_changed and item_changed:
                    found = True
                    break
            if found:
                break
        if found:
            break
    assert found


def test_visible_layout_and_first_choice_metrics(client, database_path):
    path = create(client)
    current = session(client, path)
    data = fetch(client, path, "/carousels", current)
    details = choice(data)
    other = create(client)
    unrelated = session(client, other)
    assert send(client, other, "launch", unrelated, **details).status_code == 422
    assert send(client, path, "launch", current, **(details | {"game": "unknown"})).status_code == 422

    feed = details["feed"]
    assert send(client, path, "carousel_impression", current, layout=data, feed=feed).is_success
    assert send(client, path, "game_impression", current, event_id="shown", **details).json()["event_id"] == "shown"
    assert send(client, path, "game_impression", current, event_id="shown", **details).json()["event_id"] == "shown"
    assert send(client, path, "game_impression", current, event_id="other", **details).json()["event_id"] == "shown"
    assert send(client, path, "click", current, event_id="shown", **details).status_code == 409
    assert send(client, path, "click", current, **details).is_success
    launch = send(client, path, "launch", current, **details).json()
    assert launch["launch_url"].startswith("/demo?")
    assert send(client, path, "return", current, parent_event_id=launch["event_id"]).is_success
    assert send(client, path, "discovery_answer", current, answer="yes", parent_event_id=launch["event_id"]).is_success
    assert rows(database_path)[-1]["impression_id"] == "shown"

    canceled = create(client)
    no_choice = session(client, canceled)
    layout = fetch(client, canceled, "/carousels", no_choice)
    assert send(client, canceled, "game_impression", no_choice, **choice(layout)).is_success
    metrics = "/api/research/carousel-analytics"
    result = client.get(metrics).json()
    assert result["discovery"]["eligible_sessions"] == 2
    for goal in ["launch", "confirmed"]:
        assert result["discovery"][goal]["count"] == 1
        assert result["discovery"][goal]["without_outcome"] == 1
        assert result["discovery"][goal]["median_visible_games"] == 1
        assert result["discovery"][goal]["success_at"]["5"] == {"count": 1, "rate": None}
    assert result["counts"]["game_impression"] == 2
    assert result["synthetic_catalog_events"] == sum(result["counts"].values())
    assert client.get(metrics, params={"source": "simulated"}).json()["discovery"]["eligible_sessions"] == 0
    export = client.get(metrics + "/export", params={"format": "json"}).json()
    assert all(row["profile_id"] not in path for row in export)
    assert export[1]["event_id"] == export[-2]["impression_id"]
    assert not any(row["simulated"] for row in export)


def test_scopes_skip_undo_reload_and_reset(client, database_path):
    path = create(client, ["puzzles"])
    first_session = session(client, path)
    data = fetch(client, path, "/carousels", first_session)
    original = choice(data)
    skip = send(client, path, "skip", first_session, event_id="skip-once", **original)
    assert skip.is_success
    assert send(client, path, "skip", first_session, event_id="skip-once", **original).is_success
    assert not fetch(client, path, "/carousel-research", first_session)["profile"]["dislikes"]
    assert original["game"] not in {game for _, games in fingerprint(
        fetch(client, path, "/carousels", first_session)) for game in games}
    assert send(client, path, "undo", first_session, parent_event_id="skip-once", event_id="undo-skip").is_success
    assert send(client, path, "undo", first_session, parent_event_id="skip-once", event_id="undo-skip").is_success
    assert send(client, path, "undo", first_session, parent_event_id="skip-once").status_code == 409
    assert sum(row["event_type"] == "skip" for row in rows(database_path)) == 1
    assert sum(row["event_type"] == "undo" for row in rows(database_path)) == 1

    persistent = send(client, path, "feedback", first_session, **original, reaction="like")
    assert persistent.is_success
    with_context = session(client, path, {"goal": "solve", "theme": "puzzles"})
    assert with_context["session_id"] != first_session["session_id"]
    assert session(client, path) == with_context
    themed = fetch(client, path, "/carousels", with_context)
    today = next(row for row in themed["carousels"] if row["scope"] == "session")
    assert all("puzzles" in item["game"]["genres"] for item in today["items"])
    assert send(client, path, "feed_open", with_context, layout=themed, feed=today["feed_id"]).is_success
    card = fetch(client, path, "/carousel-card", with_context)
    assert fetch(client, path, "/carousel-card", with_context) == card
    played = {"layout": card, "feed": card["feed"]["feed_id"], "game": card["item"]["game_id"]}
    assert send(client, path, "save", with_context, **played).is_success
    assert send(client, path, "feedback", with_context, **played, reaction="dislike").is_success
    assert send(client, path, "feedback", with_context, **played, reaction="dislike").status_code == 409
    research = fetch(client, path, "/carousel-research", with_context)
    assert research["profile"]["likes"] == [original["game"]]
    assert research["session_profile"]["dislikes"] == [played["game"]]
    assert research["feedback"]["scope"] == "session"
    returned = session(client, path, {})
    latest = fetch(client, path, "/carousel-research", returned)
    assert latest["profile"]["likes"] == [original["game"]]
    assert not latest["session_profile"]["dislikes"]
    assert {item["game_id"] for item in client.get(path + "/saved").json()} == {original["game"], played["game"]}
    assert client.put(path + "/genres", json={"genres": ["race"]}).json()["genres"] == ["race"]
    assert client.post(path + "/reset").status_code == 204
    assert client.get(path + "/saved").json() == client.get(path + "/events").json() == []
    assert client.get(path).json()["genres"] == []
    assert not rows(database_path)


def test_focus_exhaustion_and_old_database(client, database_path):
    path = create(client)
    current = session(client, path)
    data = fetch(client, path, "/carousels", current)
    feed = next(row for row in data["carousels"] if row["feed_id"] == "for-you")
    assert send(client, path, "feed_open", current, layout=data, feed=feed["feed_id"]).is_success
    played = set()
    for _ in range(40):
        card = fetch(client, path, "/carousel-card", current)
        if card["item"] is None:
            break
        assert card["feed"]["feed_id"] == feed["feed_id"]
        item = card["item"]["game_id"]
        assert item not in played
        played.add(item)
        assert send(client, path, "skip", current, layout=card, feed=feed["feed_id"], game=item).is_success
    assert len(played) == 32
    assert fetch(client, path, "/carousel-card", current)["item"] is None
    assert client.get(path + "/next").json() is None

    # Restart with the same file and keep the exhausted focus/session and the event journal.
    with TestClient(create_app(database_path=database_path)) as restarted:
        assert session(restarted, path) == current
        assert fetch(restarted, path, "/carousel-card", current)["item"] is None
        assert len(restarted.get(path + "/events").json()) == len(played)


def test_study_assignment_and_rotation_are_stable(client, monkeypatch):
    ids = iter(UUID(int=value) for value in range(1, 13))
    monkeypatch.setattr("src.api.storage.uuid4", lambda: next(ids))
    variants = set()
    for _ in range(12):
        path = create(client, ["race"])
        study = session(client, path, channel="study")
        variants.add(study["variant"])
        assert study["experiment_id"] == "carousel-rank-v1"
        assert session(client, path, channel="study") == study
        contextual = session(client, path, {"mood": "calm"}, "study")
        assert contextual["session_id"] != study["session_id"]
        assert contextual["variant"] == study["variant"]
        assert fingerprint(fetch(client, path, "/carousels", contextual)) == fingerprint(
            fetch(client, path, "/carousels", contextual))
        assert not session(client, path)["variant"]
        if len(variants) == 2:
            break
    assert variants == {"fixed", "personal"}


def test_pilot_form_export_and_reset(client):
    path = create(client)
    normal = session(client, path)
    form = path + "/carousel-pilot-note"
    assert client.put(form, json={"session_id": normal["session_id"], "ease": 4, "obstacle": "none"}).status_code == 422
    pilot = session(client, path, {"goal": "solve"}, "pilot-single")
    layout = fetch(client, path, "/carousels", pilot)
    assert [row["feed_id"] for row in layout["carousels"]] == ["pilot-general"]
    note = {"session_id": pilot["session_id"], "ease": 4, "obstacle": "navigation"}
    assert client.put(form, json=note).status_code == 204
    assert client.put(form, json=note | {"ease": 5}).status_code == 204
    export = "/api/research/carousel-analytics/pilot-export"
    assert "single," in client.get(export).text
    assert ",5,navigation" in client.get(export).text
    assert path.split("/")[-1] not in client.get(export).text
    client.post(path + "/reset")
    assert len(client.get(export).text.splitlines()) == 1


def test_additive_schema_preserves_old_profile(client, database_path):
    path = create(client, ["race"])
    game = client.get(path + "/next").json()
    assert client.post(path + "/feedback", json={"game_id": game["game_id"], "reaction": "like"}).is_success

    # Remove the new schema, leaving an actual stable-v1 profile and journal.
    with sqlite3.connect(database_path) as db:
        db.execute("DROP VIEW carousel_effective_reactions")
        for table in ("carousel_events", "carousel_pilot_notes", "carousel_focus", "carousel_sessions", "carousel_settings"):
            db.execute(f"DROP TABLE {table}")
    with TestClient(create_app(database_path=database_path)) as upgraded:
        assert upgraded.get(path).json()["genres"] == ["race"]
        assert upgraded.get(path + "/saved").json()[0]["game_id"] == game["game_id"]
        current = session(upgraded, path)
        report = fetch(upgraded, path, "/carousel-research", current)
        assert report["profile"]["likes"] == [game["game_id"]]


def test_release_calls_agent_b_and_recomputes_actual_agent_a_membership(client, app):
    from src.recommender.carousels import CarouselRanker

    assert isinstance(app.state.shelves.ranker.ranker, CarouselRanker)
    path = create(client, ["race"])
    current = session(client, path)
    result = fetch(client, path, "/carousels", current)
    assert result["algorithm_version"] == "carousel-ranker-v1"
    assert result["surprise"]
    report = client.get("/api/research/enrichment-demo").json()
    assert report["synthetic"]
    description, final = report["snapshots"]
    assert description["games"][0]["game_id"] == final["games"][0]["game_id"] == "enrich-beacon-archive"
    previous_feeds = {row["feed_id"] for row in description["games"][0]["memberships"]}
    current_feeds = {row["feed_id"] for row in final["games"][0]["memberships"]}
    assert "today" not in previous_feeds and "today" in current_feeds
    today = next(row for row in final["games"][0]["memberships"] if row["feed_id"] == "today")
    assert today["score"] == pytest.approx(sum(part["value"] for part in today["contributions"]))


def test_pilot_conditions_can_see_and_react_to_the_same_game(client):
    path = create(client)
    normal = session(client, path)
    ordinary = fetch(client, path, "/carousels", normal)
    single = session(client, path, {"goal": "solve"}, "pilot-single")
    layout = fetch(client, path, "/carousels", single)
    selected = choice(layout)
    assert send(client, path, "click", single, **selected).is_success
    card = fetch(client, path, "/carousel-card", single)
    focus = {"layout": card, "feed": card["feed"]["feed_id"], "game": card["item"]["game_id"]}
    assert send(client, path, "game_impression", single, **focus).is_success
    assert send(client, path, "feedback", single, **focus, reaction="like").is_success
    assert card["item"]["game_id"] == selected["game"]

    shelf = session(client, path, {"goal": "solve"}, "pilot-shelf")
    second = fetch(client, path, "/carousels", shelf)
    row = next(row for row in second["carousels"] if any(
        item["game_id"] == selected["game"] for item in row["items"]
    ))
    assert send(client, path, "feedback", shelf, layout=second,
                feed=row["feed_id"], game=selected["game"], reaction="dislike").is_success
    assert fetch(client, path, "/carousel-research", single)["session_profile"]["likes"] == [selected["game"]]
    assert fetch(client, path, "/carousel-research", shelf)["session_profile"]["dislikes"] == [selected["game"]]
    assert not fetch(client, path, "/carousel-research", normal)["profile"]["likes"]
    assert fingerprint(fetch(client, path, "/carousels", normal)) == fingerprint(ordinary)


def test_snapshot_switch_uses_one_published_generation(monkeypatch, database_path):
    from src.api.catalog import FIXTURES

    snapshot = FIXTURES / "enrichment" / "handoff" / "final"
    monkeypatch.setenv("RECO_SNAPSHOT_PATH", str(snapshot))
    with TestClient(create_app(database_path=database_path)) as configured:
        path = create(configured)
        current = session(configured, path)
        data = fetch(configured, path, "/carousels", current)
        assert data["synthetic"]
        assert {item["game_id"] for row in data["carousels"] for item in row["items"]} == {"enrich-beacon-archive"}
        report = fetch(configured, path, "/carousel-research", current)
        assert report["evidence"][0]["game_id"] == "enrich-beacon-archive"
        assert any(row["tag_id"] == "skills.logic" for row in report["evidence"][0]["aspects"])
