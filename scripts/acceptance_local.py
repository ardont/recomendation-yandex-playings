"""Run mandatory acceptance against the exact release candidate, without touching user DBs.

Run from the candidate checkout using Python 3.13 after installing requirements-dev
and Playwright Chromium. Output is local; only summary.json is intended for sharing.
This helper is deliberately separate from the candidate commit.
"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

TARGET = "11fb9a382047b9c9bdf1a13a1cf472862d93aa45"
SNAPSHOT = "0133fc274f6b2780db7b3a9b3f1fbf719c991a2956ae11c4a069bb3397dd752c"
MANIFEST = "d64b7919696eba377c635204d98235d2a337836fe36a71f8563b7c8fa86b21d3"
PREVIOUS = "994e851b742dc796d934ff29ea0d151a5807123cd9729c78b6db15ac9cc3249b"
PREVIOUS_MANIFEST = "8edcc2e8bb192f726ff3ad929bdc5c53f5727606e0cff7284175256ee5bcabab"

def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

def junit(path):
    if not path.is_file():
        return None
    tests = ET.parse(path).findall(".//testcase")
    return {"tests": len(tests), "failed": sum(t.find("failure") is not None for t in tests),
            "errors": sum(t.find("error") is not None for t in tests),
            "skipped": sum(t.find("skipped") is not None for t in tests),
            "skipped_tests": [t.get("name") for t in tests if t.find("skipped") is not None]}

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.cwd())
    p.add_argument("--snapshot", type=Path, required=True)
    p.add_argument("--previous", type=Path)
    p.add_argument("--replay", type=Path)
    p.add_argument("--live-links", action="store_true", help="Opt in to the existing bounded external URL checks")
    p.add_argument("--baseline-repo", type=Path, help="Optional same-machine performance comparison (not a release gate)")
    p.add_argument("--output", type=Path)
    a = p.parse_args(argv)
    repo = a.repo.resolve()
    snapshot = a.snapshot.resolve()
    out = (a.output or repo / "data/local" / ("acceptance-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))).resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = {"expected_commit": TARGET, "expected_snapshot": SNAPSHOT, "expected_manifest_sha256": MANIFEST,
              "timestamp_utc": datetime.now(timezone.utc).isoformat(), "platform": platform.platform(),
              "python": platform.python_version(), "machine": platform.machine(), "cpu_count": os.cpu_count(),
              "status": "BLOCKED", "steps": {}, "blockers": [],
              "human_pilot": {"status": "not_verified", "confirmed_participants": 0},
              "jury_delivery": "requires separate confirmation by organizer",
              "performance": "not_run"}
    def save():
        (out / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    def block(reason):
        report["blockers"].append(reason)
        save()
        print("BLOCKED:", reason, flush=True)
    def step(name, command, env, xml=None, required=True):
        print("RUN", name, flush=True)
        started = time.monotonic()
        result = {"exit_code": None}
        try:
            with (out / (name + ".log")).open("w", encoding="utf-8") as log:
                proc = subprocess.run(command, cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT, check=False)
            result["exit_code"] = proc.returncode
            if xml is not None:
                result["junit"] = junit(xml)
        except (OSError, ET.ParseError) as err:
            result["error_type"] = type(err).__name__
        result["seconds"] = round(time.monotonic() - started, 3)
        passed = result["exit_code"] == 0 and (xml is None or
            (result.get("junit") is not None and result["junit"]["tests"] > 0 and
             not any(result["junit"][k] for k in ("failed", "errors", "skipped"))))
        result["status"] = "PASS" if passed else "FAIL_OR_INCOMPLETE"
        report["steps"][name] = result
        save()
        print(name, result["status"], flush=True)
        if required and not passed:
            block(name + ": failed or skipped; inspect local log")
        return passed

    save()
    try:
        report["commit"] = git(repo, "rev-parse", "HEAD")
        report["tracked_changes"] = bool(git(repo, "status", "--porcelain", "--untracked-files=no"))
    except (OSError, subprocess.CalledProcessError):
        block("Not a readable candidate Git checkout")
        return 2
    if report["commit"] != TARGET or report["tracked_changes"]:
        block("Use the exact clean tracked candidate SHA")
        return 2
    if sys.version_info[:2] != (3, 13):
        block("Use Python 3.13 with the candidate dependencies")
        return 2
    manifest = snapshot / "manifest.json"
    if not manifest.is_file():
        block("Missing manifest.json; request the authorized real delivery. No fallback.")
        return 2
    report["actual_manifest_sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    if report["actual_manifest_sha256"] != MANIFEST:
        block("Manifest SHA mismatch")
        return 2
    env = {k: v for k, v in os.environ.items() if not k.startswith("RECO_")}
    env["HF_HUB_OFFLINE"] = "1"
    py = sys.executable
    if not step("verify_real_snapshot", [py, "-m", "scripts.run_stage7_release", "--snapshot", str(snapshot), "--verify-only"], env):
        return 2
    # The strict launcher verified coverage, hashes and a real CPU smoke test.
    report["snapshot_verified"] = True
    save()
    regression = out / "regression.xml"
    step("regression", [py, "-m", "pytest", "-q", "--ignore=tests/test_stage7_real_browser.py",
                        "--junitxml", str(regression)], env, regression)
    step("cpu_smoke", [py, "-m", "scripts.smoke_cpu"], env)
    step("node_demo", ["node", "--test", "tests/demo_profiles.test.mjs"], env)
    step("offline_ml", [py, "-m", "scripts.evaluate_product", "--output", str(out / "offline_ml")], env)
    if report["steps"]["offline_ml"]["status"] == "PASS":
        try:
            ml = json.loads((out / "offline_ml" / "product_benchmark.json").read_text())
            if ml["commit"] != TARGET or not ml["synthetic"] or len(ml["profiles"]) < 3:
                raise ValueError("Unexpected ML provenance")
            report["offline_ml"] = {"synthetic": True, "holdout_previously_used": ml["holdout_previously_used"],
                                    "profiles": len(ml["profiles"]), "mean_quality": ml["mean_quality"]}
        except (OSError, ValueError, KeyError, TypeError):
            block("Offline ML report missing or provenance mismatch")
    real = dict(env, RECO_STAGE7_SMOKE_SNAPSHOT=str(snapshot),
                RECO_STAGE7_SMOKE_MANIFEST_SHA256=MANIFEST)
    if a.previous:
        previous = a.previous.resolve()
        if (previous / "manifest.json").is_file() and hashlib.sha256((previous / "manifest.json").read_bytes()).hexdigest() == PREVIOUS_MANIFEST:
            real.update(RECO_STAGE7_SMOKE_PREVIOUS_SNAPSHOT=str(previous),
                        RECO_STAGE7_SMOKE_PREVIOUS_MANIFEST_SHA256=PREVIOUS_MANIFEST)
        else:
            block("Previous snapshot missing or wrong manifest hash")
    if a.replay:
        if a.replay.is_file():
            real["RECO_STAGE7_SMOKE_ENRICHMENT_REPLAY"] = str(a.replay.resolve())
        else:
            block("Enrichment replay missing")
    if a.live_links:
        real["RECO_STAGE7_CHECK_LIVE_LINKS"] = "1"
    real_xml = out / "real.xml"
    step("real_browser", [py, "-m", "pytest", "-q", "tests/test_stage7_real_browser.py",
                          "--junitxml", str(real_xml)], real, real_xml)
    if a.baseline_repo:
        perf = out / "latency-real.json"
        if step("performance", [py, "-m", "scripts.measure_product_latency",
                                "--snapshot", str(snapshot), "--baseline-repo", str(a.baseline_repo.resolve()),
                                "--output", str(perf)], env, required=False):
            report["performance"] = json.loads(perf.read_text())
        else:
            report["performance"] = "measurement_failed"
    report["status"] = "TECHNICAL_PASS_PENDING_JURY_ACCESS" if not report["blockers"] else "BLOCKED"
    save()
    print("REPORT:", out / "summary.json", flush=True)
    print("RESULT:", report["status"], flush=True)
    return 0 if not report["blockers"] else 2

if __name__ == "__main__":
    raise SystemExit(main())
