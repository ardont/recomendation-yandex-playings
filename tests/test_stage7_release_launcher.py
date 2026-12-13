"""Launcher contract tests; the existing Stage 7 suite exercises the real API."""
import json
import subprocess
from unittest.mock import Mock

import pytest

from scripts import run_stage7_release as launcher


@pytest.fixture
def snapshot(tmp_path):
    directory = tmp_path / "snapshot"
    directory.mkdir()
    (directory / "manifest.json").write_text("{}", encoding="utf-8")
    return directory


def verified_report(**overrides):
    report = {
        "status": "snapshot_verified",
        "snapshot_id": launcher.SNAPSHOT_ID,
        "manifest_sha256": launcher.MANIFEST_SHA,
        "coverage": {"games": 500, "semantic_rows": 500, "embedding_dimensions": 384},
    }
    report.update(overrides)
    return subprocess.CompletedProcess([], 0, json.dumps(report), "")


def test_missing_snapshot_never_runs_server(tmp_path, monkeypatch):
    run, call = Mock(), Mock()
    monkeypatch.setattr(launcher.subprocess, "run", run)
    monkeypatch.setattr(launcher.subprocess, "call", call)
    with pytest.raises(SystemExit) as exc:
        launcher.main(["--snapshot", str(tmp_path / "missing")])
    assert exc.value.code == 2
    run.assert_not_called()
    call.assert_not_called()


def test_failed_smoke_never_runs_server(snapshot, monkeypatch):
    monkeypatch.setattr(launcher.subprocess, "run", Mock(
        return_value=subprocess.CompletedProcess([], 1, '{"status":"failed"}', "")))
    call = Mock()
    monkeypatch.setattr(launcher.subprocess, "call", call)
    assert launcher.main(["--snapshot", str(snapshot)]) == 1
    call.assert_not_called()


@pytest.mark.parametrize("report", [
    verified_report(snapshot_id="wrong"),
    verified_report(manifest_sha256="wrong"),
    verified_report(coverage={"games": 30, "semantic_rows": 30, "embedding_dimensions": 384}),
    subprocess.CompletedProcess([], 0, "not json", ""),
])
def test_unexpected_report_never_runs_server(snapshot, monkeypatch, report):
    monkeypatch.setattr(launcher.subprocess, "run", Mock(return_value=report))
    call = Mock()
    monkeypatch.setattr(launcher.subprocess, "call", call)
    assert launcher.main(["--snapshot", str(snapshot)]) == 1
    call.assert_not_called()


def test_verify_only_and_clean_environment(snapshot, tmp_path, monkeypatch):
    monkeypatch.setenv("RECO_CATALOG_PATH", "/old/synthetic.json")
    monkeypatch.setenv("RECO_FEATURES_PATH", "/old/features.jsonl")
    run, call = Mock(return_value=verified_report()), Mock()
    monkeypatch.setattr(launcher.subprocess, "run", run)
    monkeypatch.setattr(launcher.subprocess, "call", call)
    database = tmp_path / "new" / "test.sqlite3"
    assert launcher.main(["--snapshot", str(snapshot), "--db", str(database), "--verify-only"]) == 0
    env = run.call_args.kwargs["env"]
    assert "RECO_CATALOG_PATH" not in env and "RECO_FEATURES_PATH" not in env
    assert env["RECO_SNAPSHOT_MANIFEST_SHA256"] == launcher.MANIFEST_SHA
    assert "--smoke" in run.call_args.args[0]
    assert not database.parent.exists()
    call.assert_not_called()


def test_verified_release_starts_with_pinned_environment(snapshot, tmp_path, monkeypatch):
    run, call = Mock(return_value=verified_report()), Mock(return_value=0)
    monkeypatch.setattr(launcher.subprocess, "run", run)
    monkeypatch.setattr(launcher.subprocess, "call", call)
    database = tmp_path / "state" / "release.sqlite3"
    assert launcher.main(["--snapshot", str(snapshot), "--db", str(database), "--port", "8008"]) == 0
    assert call.call_args.args[0][-2:] == ["--port", "8008"]
    env = call.call_args.kwargs["env"]
    assert env["RECO_SNAPSHOT_PATH"] == str(snapshot.resolve())
    assert env["RECO_SNAPSHOT_MANIFEST_SHA256"] == launcher.MANIFEST_SHA
    assert env["RECO_DB_PATH"] == str(database.resolve())
    assert database.parent.is_dir()
