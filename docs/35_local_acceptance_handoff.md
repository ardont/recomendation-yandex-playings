# Local acceptance handoff — exact candidate 11fb9a382047b9c9bdf1a13a1cf472862d93aa45

The release remains a draft. This branch carries a helper only, not a new product release.
Verified synthetic CI: [49086662641](https://github.com/ardont/recomendation-yandex-playings/actions/runs/49086662641).
Real data is not in GitHub; use the approved local copy. No raw catalog, logs or DB should be pushed.

## Run on the defense Mac

Keep the existing server / checkout intact. Create a fresh worktree:
```bash
git fetch origin
git worktree add --detach ../igroteka-acceptance 11fb9a382047b9c9bdf1a13a1cf472862d93aa45
cd ../igroteka-acceptance
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-cpu.lock -r requirements-dev.txt
python -m playwright install chromium
git show origin/codex/igroteka-real-acceptance:scripts/acceptance_local.py > /tmp/igroteka-acceptance.py
```

Find the delivered folders, not the manifest itself. Then run:

```bash
python /tmp/igroteka-acceptance.py --snapshot "$STAGE7_SNAPSHOT" --previous "$PREVIOUS_SNAPSHOT" --replay "$ENRICHMENT_REPLAY" --live-links
```

The previous snapshot is the authorized first-30 snapshot, ID 994e851b742dc796d934ff29ea0d151a5807123cd9729c78b6db15ac9cc3249b.
Replay is the Agent A catalog_replay.json with its adjacent store/snapshots.
If a delivery is absent, omit the corresponding flag; its test will be skipped and the report remains BLOCKED.
To measure real HTTP performance also pass --baseline-repo pointing to a clean worktree of the old RC (703e3a4760446f75c196d7c92c6d5c77a9fef39f).
The helper never publishes or touches the running defense DB. It checks exact candidate and manifest hash, then verifies real CPU smoke, regression, Node, offline ML and all real-browser scenarios.
It saves local logs and summary.json to data/local/acceptance-*. Share the summary only after reviewing it. Do not share raw logs, SQLite, or raw snapshot publicly.
Even technical PASS requires confirmation of jury access and permission for delivery before stable release.
