"""Check an authorized snapshot and optionally exercise the storefront on CPU."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from scripts.smoke_cpu import application, fetch, profile
from src.api.carousel_ranking import RELEASE_ALGORITHM_VERSION
from src.api.release_snapshot import load_release_snapshot
from src.ingestion.validation import check_launch_urls

JURY_GENRES = (None, "puzzles", "race")


def smoke(snapshot):
    config = {
        "RECO_SNAPSHOT_PATH": str(snapshot.path),
        "RECO_SNAPSHOT_MANIFEST_SHA256": snapshot.manifest_sha256,
        "RECO_TAXONOMY_PATH": str(snapshot.taxonomy.resolve()),
    }
    outcomes, launch_games = [], []
    with TemporaryDirectory(prefix="reco-stage7-") as directory, application(
        Path(directory) / "product.sqlite3", **config,
    ) as base:
        info = fetch(base + "/api/catalog")
        if info["snapshot_id"] != snapshot.snapshot_id or info["synthetic"]:
            raise ValueError("Витрина загрузила другой снимок")
        for genre in JURY_GENRES:
            guest = profile(base)
            if genre:
                fetch(guest + "/genres", "PUT", {"genres": [genre]})
            session = fetch(guest + "/carousel-session", "POST", {})
            session_id = session["session_id"]
            layout = fetch(guest + "/carousels?session_id=" + session_id)
            if layout["algorithm_version"] != RELEASE_ALGORITHM_VERSION:
                raise ValueError("Витрина не использует проверенный CarouselRanker")
            rows = layout["carousels"]
            if not rows:
                raise ValueError("Витрина пуста для одного из профилей жюри")
            first = rows[0]
            game_id = first["items"][0]["game_id"]
            response = fetch(guest + "/events", "POST", {
                "event_type": "launch", "event_id": str(uuid4()), "session_id": session_id,
                "layout_token": layout["layout_token"], "feed_id": first["feed_id"], "game_id": game_id,
            })
            game = snapshot.catalog.games[game_id]
            if response["launch_url"] != game.launch_url:
                raise ValueError("Адрес перехода не совпадает с закреплённым каталогом")
            outcomes.append({"genre": genre, "feeds": len(rows), "first_feed": first["feed_id"]})
            launch_games.append({"game_id": game_id, "launch_url": game.launch_url})
    return outcomes, launch_games


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--taxonomy", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--smoke", action="store_true", help="Run the real API locally on an empty database")
    parser.add_argument("--check-launch-links", action="store_true",
                        help="Also make bounded HEAD requests for the sampled authorized URLs")
    args = parser.parse_args()
    exit_status = 0
    try:
        snapshot = load_release_snapshot(args.snapshot, args.taxonomy, args.manifest_sha256)
        report = {
            "status": "snapshot_verified", "snapshot_id": snapshot.snapshot_id,
            "manifest_sha256": snapshot.manifest_sha256, "coverage": snapshot.coverage,
        }
        if args.smoke or args.check_launch_links:
            report["jury_profiles"], games = smoke(snapshot)
        if args.check_launch_links:
            checked = check_launch_urls(games, stop_on_block=True)
            report["launch_url_head_checks"] = checked
            expected = len({game["launch_url"] for game in games})
            if len(checked) != expected or any(not 200 <= (row["status"] or 0) < 300 for row in checked):
                report["status"] = "launch_links_need_review"
                exit_status = 2
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return exit_status


if __name__ == "__main__":
    raise SystemExit(main())
