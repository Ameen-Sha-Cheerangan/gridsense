from contextlib import contextmanager

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.db import get_conn
from app.main import app
from app.services.drift import classify, psi


class FakePool:
    @contextmanager
    def connection(self, timeout=None):
        yield FakeConn()

    def close(self):
        pass


class FakeConn:
    def execute(self, *a, **k):
        return self

    def fetchone(self):
        return {"ok": 1}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr("app.main.open_pool", lambda dsn: FakePool())
    app.dependency_overrides[get_conn] = lambda: FakeConn()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def token(client, user="admin"):
    r = client.post("/api/v1/auth/login", json={"username": user, "password": "gridsense"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_health_and_request_id_echo(client):
    r = client.get("/health", headers={"X-Request-ID": "abc123"})
    assert r.status_code == 200 and r.headers["X-Request-ID"] == "abc123"


def test_login_wrong_password_gives_envelope(client):
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "nope"})
    assert r.status_code == 401
    assert set(r.json()) == {"code", "message", "request_id"}


def test_login_validation_error(client):
    r = client.post("/api/v1/auth/login", json={"username": ""})
    assert r.status_code == 422 and r.json()["code"] == "validation_error"


def test_me_requires_token(client):
    assert client.get("/api/v1/auth/me").status_code == 401


def test_me_returns_role(client):
    r = client.get("/api/v1/auth/me", headers=token(client, "operator"))
    assert r.json() == {"username": "operator", "role": "operator"}


def test_platform_endpoints_are_admin_only(client):
    r = client.get("/api/v1/platform/models", headers=token(client, "operator"))
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


def test_models_without_mlflow_is_degraded_not_error(client, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "")
    r = client.get("/api/v1/platform/models", headers=token(client))
    assert r.status_code == 200 and r.json()["source"] in ("unavailable", "mlflow")


def test_psi_detects_shift():
    rng = np.random.default_rng(0)
    ref = rng.normal(0, 1, 5000)
    assert classify(psi(ref, rng.normal(0, 1, 5000))) == "stable"
    assert classify(psi(ref, rng.normal(1.5, 1, 5000))) == "major"


def test_pool_checks_a_connection_before_handing_it_out(monkeypatch):
    """After a database restart the pool's old connections are dead: the check replaces them, so the first request
    does not fail (docs/runbook.md, "Database down")."""
    from psycopg_pool import ConnectionPool

    from app.core import db
    seen = {}

    class Pool:
        check_connection = ConnectionPool.check_connection

        def __init__(self, *a, **kw):
            seen.update(kw)

        def open(self, wait=True):
            pass
    monkeypatch.setattr(db, "ConnectionPool", Pool)
    db.open_pool("postgresql://x")
    assert seen["check"] is ConnectionPool.check_connection
