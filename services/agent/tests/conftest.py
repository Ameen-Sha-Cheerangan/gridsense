"""A fake database so tests run without Docker. Put the rows each query should return in conn.rows, in order.
Tests never reach a language model: the key is emptied here, so the app's client is not configured and triage uses
the rules; tests of the model path pass a FakeLLM."""
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient

os.environ["LLM_API_KEY"] = ""                                   # before the settings are first read

from app.core.config import get_settings  # noqa: E402
from app.core.db import get_conn, get_conn_or_none  # noqa: E402
from app.main import app  # noqa: E402
from app.services import outbox  # noqa: E402


class FakeConn:
    def __init__(self):
        self.rows: list[list[dict]] = []   # one list of rows per query, in the order the code runs them
        self.sql: list[str] = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self._cur = self.rows.pop(0) if self.rows else []
        self.rowcount = len(self._cur)
        return self

    def fetchone(self):
        return self._cur[0] if self._cur else None

    def fetchall(self):
        return self._cur

    @contextmanager
    def transaction(self):
        yield


class FakePool:
    @contextmanager
    def connection(self, timeout=None):
        yield FakeConn()

    def close(self):
        pass


@pytest.fixture
def conn():
    return FakeConn()


@pytest.fixture(autouse=True)
def empty_outbox():
    """Runs kept while the database was down live in the process: no test may see another test's."""
    outbox.clear()
    yield
    outbox.clear()


@pytest.fixture
def client(monkeypatch, conn):
    monkeypatch.setattr("app.main.open_pool", lambda dsn: FakePool())
    app.dependency_overrides[get_conn] = lambda: conn
    app.dependency_overrides[get_conn_or_none] = lambda: conn
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def auth(role="operator", user="tester"):
    """A token signed like the platform's login would sign it."""
    now = datetime.now(timezone.utc)
    tok = jwt.encode({"sub": user, "role": role, "iat": now, "exp": now + timedelta(hours=1)},
                     get_settings().jwt_secret, algorithm="HS256")
    return {"Authorization": f"Bearer {tok}"}
