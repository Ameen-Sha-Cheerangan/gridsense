"""A fake database so tests run without Docker (used by the contract test). Put the rows each query should return
in conn.rows, in order. test_api.py keeps its own simpler client fixture."""
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_conn
from app.main import app


class FakeConn:
    def __init__(self):
        self.rows: list[list[dict]] = []   # one list of rows per query, in the order the code runs them

    def execute(self, sql, params=None):
        self._cur = self.rows.pop(0) if self.rows else [{"ok": 1}]
        return self

    def fetchone(self):
        return self._cur[0] if self._cur else None

    def fetchall(self):
        return self._cur


class FakePool:
    @contextmanager
    def connection(self, timeout=None):
        yield FakeConn()

    def close(self):
        pass


@pytest.fixture
def conn():
    return FakeConn()


@pytest.fixture
def client(monkeypatch, conn):
    monkeypatch.setattr("app.main.open_pool", lambda dsn: FakePool())
    app.dependency_overrides[get_conn] = lambda: conn
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def login(client, user: str = "admin") -> dict:
    r = client.post("/api/v1/auth/login", json={"username": user, "password": "gridsense"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
