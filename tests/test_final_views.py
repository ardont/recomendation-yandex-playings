from types import SimpleNamespace
import pytest
from src.api.final_views import radar, pseudo

def row(scores, unknowns=()):
    return SimpleNamespace(scores=scores, unknowns=unknowns)

def test_radar_unknown_signed_and_normalized():
    rows = {"a": row({"skills.logic": .8, "skills.timing": .9}),
            "b": row({"skills.logic": .4, "skills.timing": 1}, ("skills.timing",))}
    result = radar({"likes":["a"],"dislikes":["b"]}, rows)
    assert result[0]["value"] == pytest.approx(.2)
    assert result[0]["known"] == 2
    assert result[1]["value"] == pytest.approx(.9)
    assert result[1]["known"] == 1
    assert result[2]["value"] is None
    assert radar({"likes":[],"dislikes":["a"]}, rows)[0]["signed_value"] == -.8
    assert radar({"likes":[],"dislikes":["a"]}, rows)[0]["value"] == 0
    assert all(a["value"] is None for a in radar({"likes":[],"dislikes":[]}, rows))

def test_pseudonym_does_not_expose_raw_identifier():
    assert pseudo(b"key","guest") != "guest"
    assert pseudo(b"key","guest") == pseudo(b"key","guest")
    assert pseudo(b"other","guest") != pseudo(b"key","guest")

def test_dashboard_and_admin_read_without_creating_events(client):
    profile = client.post("/api/profiles").json()["profile_id"]
    base = "/api/profiles/" + profile
    assert client.get("/profile").status_code == 200
    assert client.get("/admin").status_code == 200
    cold = client.get(base + "/dashboard").json()
    assert cold["temporary"] is None
    assert all(a["value"] is None for a in cold["permanent"])
    assert client.get("/api/research/final-overview").json()["counts"] == {}
    game = client.get(base + "/next").json()
    assert client.post(base + "/feedback", json={"game_id":game["game_id"],"reaction":"like","event_id":"test-admin-like"}).status_code == 204
    before = client.get("/api/research/final-overview").json()
    assert before["counts"]["like"] == 1
    assert all(e["profile_id"] != profile for e in before["recent"])
    assert client.get(base + "/dashboard").json()["permanent_counts"]["likes"] == 1
    assert client.get("/api/research/final-overview").json()["counts"] == before["counts"]


def test_archived_carousel_benchmark_is_marked_synthetic(client):
    data = client.get("/api/research/carousel-benchmark").json()
    assert data["synthetic"] and data["holdout_previously_used"]
    assert data["profiles"] == 8
    assert data["session_cases"] == 3
    means = {row["model"]: float(row["precision_at_5"]) for row in data["summary"]}
    assert means["M0"] == .15 and means["M3"] == .775 and means["M4"] == .6
