import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from src.api.catalog import default_catalog_path
from src.api.main import create_app


@pytest.fixture(autouse=True)
def clean_config(monkeypatch):
    for name in (
        "RECO_CATALOG_PATH", "RECO_FEATURES_PATH", "RECO_TAXONOMY_PATH", "RECO_SOURCE_TAGS_PATH",
        "RECO_EVIDENCE_PATH", "RECO_SNAPSHOT_PATH", "RECO_SNAPSHOT_MANIFEST_SHA256", "RECO_ENRICHMENT_DEMO_PATH",
        "RECO_ANALYTICS_SIMULATION_PATH", "RECO_STAGE7_ENRICHMENT_REPLAY",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def catalog_path():
    return default_catalog_path()


@pytest.fixture
def database_path(tmp_path):
    return tmp_path / "test.sqlite3"


@pytest.fixture
def app(database_path):
    return create_app(database_path=database_path)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


@pytest.fixture
def journal(database_path):
    def read(profile_id):
        with closing(sqlite3.connect(database_path)) as db:
            return db.execute(
                """SELECT kind, game_id, reaction FROM events
                   WHERE profile_id = ? ORDER BY sequence""",
                (profile_id,),
            ).fetchall()

    return read
