"""A fake database so tests run without Docker. Put the rows each query should return in conn.rows, in order.
Tests never reach a language model: the key is emptied here, so the app's client is "provider down" (quote path),
and tests of the model path pass a FakeLLM."""
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient

os.environ["LLM_API_KEY"] = ""                                   # before the settings are first read

from app.core.config import get_settings  # noqa: E402
from app.core.db import get_conn  # noqa: E402
from app.main import app  # noqa: E402
from app.rag.library import Library  # noqa: E402


class FakeConn:
    def __init__(self):
        self.rows: list[list[dict]] = []   # one list of rows per query, in the order the code runs them
        self.sql: list[str] = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self._cur = self.rows.pop(0) if self.rows else []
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


@pytest.fixture
def client(monkeypatch, conn):
    monkeypatch.setattr("app.main.open_pool", lambda dsn: FakePool())
    app.dependency_overrides[get_conn] = lambda: conn
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def use_index(client):
    """Serve a given index (instead of the one the lifespan builds from DOCS_DIR) and return the library.
    The next client's lifespan replaces it again."""
    def serve(index):
        app.state.library = Library.of(index)
        return app.state.library
    return serve


def auth(role="operator", user="tester"):
    """A token signed like the platform's login would sign it."""
    now = datetime.now(timezone.utc)
    tok = jwt.encode({"sub": user, "role": role, "iat": now, "exp": now + timedelta(hours=1)},
                     get_settings().jwt_secret, algorithm="HS256")
    return {"Authorization": f"Bearer {tok}"}
