"""Checks every service must pass. Keep this file as it is when you copy the template."""
from fastapi.routing import APIRoute

from app.main import app


def test_health_echoes_request_id(client):
    r = client.get("/health", headers={"X-Request-ID": "r1"})
    assert r.status_code == 200 and r.headers["X-Request-ID"] == "r1"


def test_model_info_has_version(client):
    assert "model_version" in client.get("/model-info").json()


def test_every_api_route_needs_a_token(client):
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/v1"):
            continue
        path = route.path.replace("{", "").replace("}", "")      # any value works for path params
        method = sorted(route.methods)[0]
        r = client.request(method, path, json={})
        assert r.status_code == 401, f"{method} {route.path} answered {r.status_code} without a token"
        assert set(r.json()) == {"code", "message", "request_id"}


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
