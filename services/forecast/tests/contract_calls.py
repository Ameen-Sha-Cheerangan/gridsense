"""Calls used by tests/test_contract.py: one per operation with a JSON success body, and a few failures whose body
must be the error envelope. Each call takes pytest's `request` and returns the response."""
from datetime import datetime, timedelta, timezone

from tests.conftest import auth

PUBLIC: set[str] = set()                     # /api/ paths that need no token
T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


def _fixtures(request):
    return request.getfixturevalue("client"), request.getfixturevalue("conn")


def _history(days: int = 14) -> list[dict]:
    return [{"ts_start": T0 + timedelta(hours=h), "load_kw": 100.0 + (h % 24)} for h in range(days * 24)]


def forecast(request):
    client, conn = _fixtures(request)
    conn.rows = [_history()]
    return client.get("/api/v1/forecast/F01?horizon=6", headers=auth())


def summary(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"feeder_id": "F01", "target_ts": T0 + timedelta(hours=h), "predicted_kw": 300.0 + h,
                   "model_version": "load-forecaster-v2"} for h in range(1, 25)]]
    return client.get("/api/v1/forecast/summary", headers=auth())


def accuracy(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"model_version": "load-forecaster-v2", "wape": 0.081, "rmse": 21.4, "days": 7},
                  {"model_version": "seasonal-naive-7d", "wape": 0.112, "rmse": 29.9, "days": 7}]]
    return client.get("/api/v1/forecast/F01/accuracy?window=7d", headers=auth("planner"))


def wrong_role(request):
    client, _ = _fixtures(request)
    return client.get("/api/v1/forecast/F01", headers=auth("engineer"))


def bad_query(request):
    client, _ = _fixtures(request)
    return client.get("/api/v1/forecast/F01?horizon=999", headers=auth())


def unknown_feeder(request):
    client, conn = _fixtures(request)
    conn.rows = [[]]
    return client.get("/api/v1/forecast/F99", headers=auth())


CALLS = {
    ("get", "/api/v1/forecast/{feeder_id}"): forecast,
    ("get", "/api/v1/forecast/summary"): summary,
    ("get", "/api/v1/forecast/{feeder_id}/accuracy"): accuracy,
}
ERRORS = {"403 wrong role": (403, wrong_role), "422 bad query": (422, bad_query),
          "404 unknown feeder": (404, unknown_feeder)}
