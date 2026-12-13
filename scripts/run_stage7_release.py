"""Strict CPU launcher for the frozen 500-game Stage 7 submission."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_ID = "0133fc274f6b2780db7b3a9b3f1fbf719c991a2956ae11c4a069bb3397dd752c"
MANIFEST_SHA = "d64b7919696eba377c635204d98235d2a337836fe36a71f8563b7c8fa86b21d3"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True,
                        help="Directory containing the delivered manifest.json")
    parser.add_argument("--db", type=Path, default=ROOT / "data/local/stage7.sqlite3")
    parser.add_argument("--replay", type=Path, help="Optional delivered catalog_replay.json")
    parser.add_argument("--port", type=int, default=8007)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    snapshot = args.snapshot.resolve()
    if not (snapshot / "manifest.json").is_file():
        parser.error("Missing manifest.json; request the authorized 500-game delivery. No demo fallback.")
    replay = args.replay.resolve() if args.replay else None
    if replay is not None and not replay.is_file():
        parser.error("--replay must point to an existing catalog_replay.json")

    # Ignore stale demo overrides inherited from previous experiments.
    env = {key: value for key, value in os.environ.items() if not key.startswith("RECO_")}
    env.update(HF_HUB_OFFLINE="1", RECO_SNAPSHOT_PATH=str(snapshot),
               RECO_SNAPSHOT_MANIFEST_SHA256=MANIFEST_SHA)
    check = subprocess.run(
        [sys.executable, "-m", "scripts.verify_stage7_snapshot", "--snapshot", str(snapshot),
         "--manifest-sha256", MANIFEST_SHA, "--smoke"],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    if check.stdout:
        print(check.stdout, end="", flush=True)
    if check.stderr:
        print(check.stderr, end="", file=sys.stderr, flush=True)
    if check.returncode:
        return check.returncode
    try:
        report = json.loads(check.stdout)
        coverage = report["coverage"]
        if (report["status"] != "snapshot_verified" or report["snapshot_id"] != SNAPSHOT_ID
                or report["manifest_sha256"] != MANIFEST_SHA or coverage["games"] != 500
                or coverage["semantic_rows"] != 500 or coverage["embedding_dimensions"] != 384):
            raise ValueError("Wrong release identity or coverage")
    except (ValueError, KeyError, TypeError) as error:
        print(f"Release verification failed: {error}", file=sys.stderr)
        return 1
    if args.verify_only:
        return 0

    database = args.db.resolve()
    database.parent.mkdir(parents=True, exist_ok=True)
    env["RECO_DB_PATH"] = str(database)
    if replay is not None:
        env["RECO_STAGE7_ENRICHMENT_REPLAY"] = str(replay)
    print(f"Starting verified real storefront: http://127.0.0.1:{args.port}/", flush=True)
    return subprocess.call(
        [sys.executable, "-m", "uvicorn", "src.api.main:app", "--host", "127.0.0.1",
         "--port", str(args.port)], cwd=ROOT, env=env,
    )


if __name__ == "__main__":
    raise SystemExit(main())
