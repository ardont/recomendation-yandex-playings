"""Run the frozen Product on a pinned Agent A/D snapshot with three test profiles."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

from scripts.smoke_cpu import application, fetch, profile
from scripts.stage7_protocol import create_json, load_snapshot, yandex_app
from src.ingestion.validation import check_launch_urls
from src.recommender.carousels import CarouselRanker
from src.recommender.engine import RecommendationEngine


def browser_check(base, games):
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(base, wait_until="domcontentloaded")
        page.get_by_role("button", name="Пропустить настройку").click()
        tile = page.locator(".shelf .tile").first
        game_id = tile.get_attribute("data-game-id")
        tile.get_by_role("button", name="Подробнее").click()
        launch = page.locator(".focus-card").get_by_role("button", name="К игре")
        expected = yandex_app(games[game_id]["launch_url"])
        frame_status = []

        def watch_frame(response):
            if (response.request.is_navigation_request()
                and urlsplit(response.url).hostname == f"app-{expected}.cdn.games.yandex.net"):
                frame_status.append(response.status)

        page.on("response", watch_frame)
        try:
            with page.expect_response(
                lambda response: response.request.is_navigation_request()
                and yandex_app(response.url) == expected and response.status == 200,
                timeout=15000,
            ) as navigation:
                launch.click()
            status = navigation.value.status
            page.wait_for_url(lambda url: yandex_app(url) == expected, wait_until="domcontentloaded", timeout=15000)
            same_app = yandex_app(page.url) == expected
            return {"mobile_catalog_rendered": True, "game_id": game_id, "status": status,
                    "navigation_to_catalog_card": same_app, "loaded": bool(same_app and status == 200),
                    "embedded_game_responded_200": 200 in frame_status}
        except Error as error:
            return {"mobile_catalog_rendered": True, "game_id": game_id, "loaded": False,
                    "error": str(error).splitlines()[0]}


def snapshot_transition(path, snapshot, selected):
    previous = load_snapshot(path)
    old = {row["game_id"]: row for row in previous.features}
    current = {row["game_id"]: row for row in snapshot.features}
    added = current.keys() - old.keys()
    return {"previous_snapshot_id": previous.snapshot_id, "previous_manifest_sha256": previous.manifest_hash,
            "previous_games": len(old), "added_games": len(added), "removed_games": len(old.keys() - current.keys()),
            "previous_feature_rows_identical": sum(current.get(key) == row for key, row in old.items()),
            "new_games_exposed_in_smoke": sorted(added & selected)}


def independent_pair(snapshot, pair, liked):
    engine = RecommendationEngine(snapshot.catalog, snapshot.features)
    ranker = CarouselRanker(engine, game_evidence=snapshot.evidence)
    preferences = {"genres": ["race"], "likes": [liked]}
    if len(set((*pair, liked))) != 3 or not set((*pair, liked)) <= engine.positions.keys():
        raise ValueError("Provide three distinct catalog IDs for the pair and the liked game")
    results = {}
    for feed in ("for-you", "reaction"):
        row = ranker.rank_feed(feed, preferences, {}, (), limit_items=len(snapshot.catalog))
        items = row["items"] if row else ()
        results[feed] = {item["game_id"]: item["score"] for item in items if item["game_id"] in pair}
        if len(results[feed]) != 2:
            raise ValueError(f"{feed}: both games must qualify for the feed")
    first, second = pair
    margins = [scores[first] - scores[second] for scores in results.values()]
    if margins[0] * margins[1] >= 0:
        raise ValueError("The pair did not reverse between the two independent feeds")
    return {"profile": preferences, "pair": pair, "scores": results, "opposite_order": True}


def smoke(path, *, fixture=False, live_urls=False, browser=False, previous=None, pair=None, liked=None):
    path = path.resolve(strict=True)
    snapshot = load_snapshot(path, fixture=fixture)
    games = {row["game_id"]: row for row in snapshot.catalog}
    genres = {genre for row in snapshot.catalog for genre in row["genres"]}
    contexts = (("cold", [], {}), ("puzzles", ["puzzles"] if "puzzles" in genres else [], {"goal": "solve"}),
                ("race", ["race"] if "race" in genres else [], {"mood": "dynamic"}))
    runs, selected = [], set()
    browser_result = None
    with TemporaryDirectory() as work:
        with application(Path(work) / "smoke.sqlite3", RECO_SNAPSHOT_PATH=str(path)) as base:
            assert fetch(base + "/api/catalog")["synthetic"] is fixture
            assert b'id="rows"' in fetch(base, raw=True)
            for name, preferred, selection in contexts:
                root = profile(base)
                fetch(root + "/genres", "PUT", {"genres": preferred})
                current = fetch(root + "/carousel-session", "POST", {"context": selection})
                layout = fetch(root + "/carousels?session_id=" + current["session_id"])
                assert layout["algorithm_version"] == "carousel-ranker-v1"
                assert layout["carousels"] and fetch(root + "/events") == []
                all_cards = [item["game_id"] for lane in layout["carousels"] for item in lane["items"]]
                assert set(all_cards) <= games.keys()
                row = layout["carousels"][0]
                card = row["items"][0]
                selected.add(card["game_id"])
                attributes = {"session_id": current["session_id"], "layout_token": layout["layout_token"],
                              "feed_id": row["feed_id"], "game_id": card["game_id"]}
                event = {"event_id": str(uuid4()), "event_type": "game_impression", **attributes}
                fetch(root + "/events", "POST", event)
                launch = fetch(root + "/launch", "POST", {"game_id": card["game_id"]})
                assert launch["launch_url"] == games[card["game_id"]]["launch_url"]
                feedback = {"event_id": str(uuid4()), "event_type": "feedback", "reaction": "like", **attributes}
                fetch(root + "/events", "POST", feedback)
                updated = fetch(root + "/carousels?session_id=" + current["session_id"])
                assert all(item["game_id"] != card["game_id"]
                           for lane in updated["carousels"] for item in lane["items"])
                runs.append({"profile": name, "genres": preferred, "context": selection,
                             "first_feed": row["feed_id"], "renderable_rows": len(layout["carousels"]),
                             "unique_cards": len(set(all_cards)), "selected_game": card["game_id"],
                             "first_feed_after_feedback": updated["carousels"][0]["feed_id"]
                             if updated["carousels"] else None, "launch_route_returns_catalog_url": True,
                             "impression_and_feedback_processed": True})
            if browser:
                browser_result = browser_check(base, games)

    url_checks = check_launch_urls([games[game_id] for game_id in sorted(selected)]) if live_urls else None
    return {"snapshot_id": snapshot.snapshot_id, "manifest_sha256": snapshot.manifest_hash,
            "fixture": fixture, "testing_with_scripted_reactions": True, "games": len(games),
            "genres": len(genres), "feature_rows": len(snapshot.features), "sidecar_rows": len(snapshot.evidence),
            "games_with_embeddings": sum(bool(row.get("semantic_embedding")) for row in snapshot.features),
            "games_with_aspects": sum(bool(row.get("scores")) for row in snapshot.features),
            "games_with_how_to_play": sum(bool(row.get("how_to_play")) for row in snapshot.catalog),
            "games_with_source_tags": sum(bool(row.get("source_tags")) for row in snapshot.catalog),
            "profiles": runs, "browser": browser_result,
            "snapshot_transition": snapshot_transition(previous, snapshot, selected) if previous else None,
            "independent_pair": independent_pair(snapshot, pair, liked) if pair else None,
            "public_url_status": None if url_checks is None else [
                {key: value for key, value in result.items() if key != "url"} for result in url_checks
            ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fixture", action="store_true")
    parser.add_argument("--check-urls", action="store_true")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--pair", nargs=2)
    parser.add_argument("--liked")
    args = parser.parse_args()
    if args.fixture and (args.check_urls or args.browser or args.previous):
        parser.error("Live and snapshot transition checks require authorized Yandex snapshots")
    if bool(args.pair) != bool(args.liked):
        parser.error("--pair and --liked must be supplied together")
    create_json(args.output, smoke(args.snapshot, fixture=args.fixture, live_urls=args.check_urls,
                                   browser=args.browser, previous=args.previous, pair=args.pair, liked=args.liked))


if __name__ == "__main__":
    main()
