import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from src.api.catalog import FIXTURES
from src.api.main import create_app


@pytest.fixture(autouse=True)
def use_stub(monkeypatch):
    monkeypatch.setenv("RECO_ENGINE", "stub")
    monkeypatch.delenv("RECO_FEATURES_PATH", raising=False)


@pytest.fixture
def catalog_path():
    return FIXTURES / "product_catalog.json"


@pytest.fixture
def database_path(tmp_path):
    return tmp_path / "test.sqlite3"


@pytest.fixture
def app(database_path, catalog_path):
    return create_app(database_path=database_path, catalog_path=catalog_path)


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
