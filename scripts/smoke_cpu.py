import json
import os
import platform
import re
import subprocess
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from urllib.request import Request, urlopen


@contextmanager
def application(database, **overrides):
    settings = {key: value for key, value in os.environ.items() if not key.startswith("RECO_")}
    settings.update(RECO_DB_PATH=str(database), HF_HUB_OFFLINE="1", **overrides)
    command = [sys.executable, "-m", "uvicorn", "src.api.main:app", "--host", "127.0.0.1", "--port", "0"]
    log_path = database.with_suffix(".log")
    with log_path.open("wb") as log:
        server = subprocess.Popen(command, env=settings, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = monotonic() + 30
            while server.poll() is None and monotonic() < deadline:
                address = re.search(
                    r"Uvicorn running on (http://127\.0\.0\.1:[0-9]+)", log_path.read_text(encoding="utf-8")
                )
                if address:
                    yield address.group(1)
                    return
                sleep(0.05)
            raise RuntimeError(log_path.read_text(encoding="utf-8"))
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


def fetch(url, method="GET", body=None, raw=False):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    with urlopen(Request(url, data=data, headers=headers, method=method), timeout=5) as response:
        if response.status == 204:
            return None
        payload = response.read()
        return payload if raw else json.loads(payload)


def profile(base):
    profile_id = fetch(base + "/api/profiles", "POST")["profile_id"]
    return base + "/api/profiles/" + profile_id


def bundled_demo(directory):
    with application(directory / "demo.sqlite3") as base:
        assert b'id="rows"' in fetch(base, raw=True)
        assert b'id="game-card"' in fetch(base + "/pick", raw=True)
        carousel_flow(base)
        assert b'id="stage4-policies"' in fetch(base + "/research/benchmarks", raw=True)
        assert fetch(base + "/api/catalog")["synthetic"] is True
        guest = profile(base)
        game = fetch(guest + "/next")
        assert game["game_id"] == "dev-007"
        assert fetch(guest + "/next") == game
        assert fetch(guest + "/research")["coverage"]["semantic"] == 32
        benchmark = fetch(base + "/api/research/benchmarks")
        assert benchmark["synthetic"] and benchmark["simulated_reactions"]
        assert [data["game_count"] for data in benchmark["stage4"]] == [32, 120]
        assert [event["kind"] for event in fetch(guest + "/events")] == ["impression"]


def carousel_flow(base):
    guest = profile(base)
    session = fetch(guest + "/carousel-session", "POST", {})
    query = "?session_id=" + session["session_id"]
    layout = fetch(guest + "/carousels" + query)
    assert layout["algorithm_version"] == "carousel-ranker-v1"
    assert 4 <= len(layout["carousels"]) <= 6
    snapshots = fetch(base + "/api/research/enrichment-demo")["snapshots"]
    assert [row["stage"] for row in snapshots] == ["description", "final"]
    memberships = [{member["feed_id"] for member in row["games"][0]["memberships"]} for row in snapshots]
    assert "today" not in memberships[0] and "today" in memberships[-1]
    row = layout["carousels"][0]
    game = row["items"][0]
    assert fetch(guest + "/events") == []
    attrs = {"session_id": session["session_id"], "layout_token": layout["layout_token"],
             "feed_id": row["feed_id"], "game_id": game["game_id"]}
    for kind in ("game_impression", "launch", "feedback"):
        fields = {"reaction": "like"} if kind == "feedback" else {}
        event = {"event_id": str(uuid4()), "event_type": kind, **attrs, **fields}
        first = fetch(guest + "/events", "POST", event)
        assert first == fetch(guest + "/events", "POST", event)
    assert fetch(guest + "/saved")[0]["game_id"] == game["game_id"]
    fetch(guest + "/events", "POST", {
        "event_id": str(uuid4()), "event_type": "undo", "session_id": session["session_id"],
        "parent_event_id": first["event_id"],
    })
    assert fetch(guest + "/saved") == []
    report = fetch(base + "/api/research/carousel-analytics")
    assert report["counts"]["game_impression"] == 1 and report["discovery"]["launch"]["count"] == 1
    fetch(guest + "/reset", "POST")
    assert fetch(guest + "/events") == []


class FixtureGame(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/game/catalog-probe":
            self.send_error(404)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"catalog-probe target")

    def log_message(self, format, *args):
        pass


def catalog_switch(directory):
    with ThreadingHTTPServer(("127.0.0.1", 0), FixtureGame) as target:
        launch_url = f"http://127.0.0.1:{target.server_port}/game/catalog-probe"
        thread = Thread(target=target.serve_forever, daemon=True)
        thread.start()
        try:
            catalog = directory / "catalog.json"
            catalog.write_text(json.dumps([{
                "game_id": "catalog-probe", "title": "Каталог для проверки подключения",
                "description": "Соберите узор из плиток.", "genres": ["puzzles"],
                "launch_url": launch_url, "source_url": launch_url, "collected_at": "2026-12-12",
                "synthetic": False,
            }]), encoding="utf-8")
            with application(
                directory / "configured.sqlite3", RECO_CATALOG_PATH=str(catalog),
                RECO_FEATURES_PATH=str(directory / "absent.jsonl"),
            ) as base:
                assert fetch(base + "/api/catalog")["synthetic"] is False
                guest = profile(base)
                fetch(guest + "/genres", "PUT", {"genres": ["puzzles"]})
                current = fetch(guest + "/carousel-session", "POST", {})
                layout = fetch(guest + "/carousels?session_id=" + current["session_id"])
                row = next(row for row in layout["carousels"] if row["feed_id"] == "for-you")
                assert row["items"][0]["game_id"] == "catalog-probe"
                outbound = fetch(guest + "/events", "POST", {
                    "session_id": current["session_id"], "event_type": "launch", "event_id": str(uuid4()),
                    "layout_token": layout["layout_token"], "feed_id": row["feed_id"], "game_id": "catalog-probe",
                })
                assert outbound["launch_url"] == launch_url and fetch(launch_url, raw=True) == b"catalog-probe target"
                game = fetch(guest + "/next")
                assert (game["game_id"], game["synthetic"]) == ("catalog-probe", False)
                assert fetch(guest + "/research")["coverage"]["semantic"] == 0
                outbound = fetch(guest + "/launch", "POST", {"game_id": game["game_id"]})["launch_url"]
                assert outbound == launch_url and fetch(outbound, raw=True) == b"catalog-probe target"
                fetch(guest + "/feedback", "POST", {"game_id": game["game_id"], "reaction": "like"})
                assert [saved["game_id"] for saved in fetch(guest + "/saved")] == [game["game_id"]]
                assert fetch(guest + "/next") is None
                fetch(guest + "/reset", "POST")
                assert fetch(guest + "/events") == [] and fetch(guest + "/saved") == []
        finally:
            target.shutdown()
            thread.join(timeout=5)


def main():
    with TemporaryDirectory() as work:
        directory = Path(work)
        bundled_demo(directory)
        catalog_switch(directory)
    print(f"{platform.system()}/{platform.machine()} Python {platform.python_version()}")
    print("Carousel product, MiniLM demo and configured v0 catalog with TF-IDF fallback passed.")


if __name__ == "__main__":
    main()
