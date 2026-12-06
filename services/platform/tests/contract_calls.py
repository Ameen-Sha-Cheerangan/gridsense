"""Calls used by tests/test_contract.py: one per operation with a JSON success body, and a few failures whose body
must be the error envelope. Each call takes pytest's `request` and returns the response."""
from datetime import datetime, timezone

import numpy as np

from app.core.config import get_settings
from app.repositories import platform_repo as repo
from app.services import model_gate
from app.services import platform_service as svc
from tests.conftest import login

PUBLIC = {"/api/v1/auth/login"}              # /api/ paths that need no token
T0 = datetime(2026, 9, 1, 0, 30, tzinfo=timezone.utc)


def _fixtures(request):
    return request.getfixturevalue("client"), request.getfixturevalue("monkeypatch")


def log_in(request):
    client, _ = _fixtures(request)
    return client.post("/api/v1/auth/login", json={"username": "operator", "password": "gridsense"})


def me(request):
    client, _ = _fixtures(request)
    return client.get("/api/v1/auth/me", headers=login(client, "engineer"))


def pipeline_status(request):
    client, mp = _fixtures(request)
    mp.setattr(repo, "latest_runs", lambda conn, limit=10: [
        {"run_id": "PL-20260901-0030", "status": "running", "started": T0, "finished": None,
         "rows_in": None, "rows_quarantined": None, "detail": None},
        {"run_id": "PL-20260831-0030", "status": "success", "started": T0, "finished": T0, "rows_in": 1250000,
         "rows_quarantined": 310, "detail": {"quarantine": {"meter_readings: negative kwh": 310}}}])
    mp.setattr(repo, "freshness", lambda conn: {"meter_readings": T0, "clean_load": T0, "weather": None})
    return client.get("/api/v1/platform/pipeline-status", headers=login(client))


def drift(request):
    client, mp = _fixtures(request)
    rng = np.random.default_rng(0)
    mp.setattr(svc, "_drift_cache", {"at": -1e9, "value": None})
    mp.setattr(repo, "max_ts", lambda conn, table: None if table == "meter_readings" else T0)
    mp.setattr(repo, "sample_values", lambda *a, **k: rng.normal(300, 40, 2000))
    return client.get("/api/v1/platform/drift", headers=login(client))


class _Registry:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"registered_models": [
            {"name": "load-forecaster", "aliases": [{"alias": "champion", "version": "3"},
                                                    {"alias": "challenger", "version": "4"}]},
            {"name": "anomaly-detector", "aliases": [{"alias": "champion", "version": "1"}]}]}


class _Mlflow:
    def __init__(self, *a, **k):
        pass

    def version(self, name, version):
        return {"tags": [{"key": "standin", "value": "true"}] if name == "anomaly-detector" else []}


def models(request):
    client, mp = _fixtures(request)
    mp.setenv("MLFLOW_TRACKING_URI", "http://mlflow.test")
    get_settings.cache_clear()                      # settings are cached; read the variable again, and again after
    request.addfinalizer(get_settings.cache_clear)
    mp.setattr(svc.httpx, "get", lambda *a, **k: _Registry())
    mp.setattr(svc, "MlflowRest", _Mlflow)
    mp.setattr(model_gate, "_metric", lambda ml, name, version, metric: 0.081 if name == "load-forecaster" else None)
    return client.get("/api/v1/platform/models", headers=login(client))


def wrong_role(request):
    client, _ = _fixtures(request)
    return client.get("/api/v1/platform/models", headers=login(client, "operator"))


def wrong_password(request):
    client, _ = _fixtures(request)
    return client.post("/api/v1/auth/login", json={"username": "admin", "password": "nope"})


def empty_username(request):
    client, _ = _fixtures(request)
    return client.post("/api/v1/auth/login", json={"username": "", "password": "x"})


CALLS = {
    ("post", "/api/v1/auth/login"): log_in,
    ("get", "/api/v1/auth/me"): me,
    ("get", "/api/v1/platform/pipeline-status"): pipeline_status,
    ("get", "/api/v1/platform/drift"): drift,
    ("get", "/api/v1/platform/models"): models,
}
ERRORS = {"403 wrong role": (403, wrong_role), "401 wrong password": (401, wrong_password),
          "422 empty username": (422, empty_username)}
