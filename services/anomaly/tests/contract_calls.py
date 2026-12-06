"""Calls used by tests/test_contract.py: one per operation with a JSON success body, and a few failures whose body
must be the error envelope. Each call takes pytest's `request` and returns the response."""
from datetime import date, datetime, timedelta, timezone

from tests.conftest import auth

PUBLIC: set[str] = set()                     # /api/ paths that need no token
T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


def _fixtures(request):
    return request.getfixturevalue("client"), request.getfixturevalue("conn")


def anomalies(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"meter_id": f"M00000{i}", "score": 3.5 - i, "rank": i, "reasons": ["38% of hours read zero"],
                   "model_version": "anomaly-detector-v2", "run_id": "AN-20260901", "scored_at": T0,
                   "feeder_id": "F01"} for i in (1, 2)]]
    return client.get("/api/v1/anomalies?feeder_id=F01&top_k=2", headers=auth())


def meter_detail(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"meter_id": "M000001", "feeder_id": "F01", "category": "residential"}],
                 [{"day": date(2026, 9, 1) + timedelta(days=d), "own": 2.0 + d, "peer_median": 6.5}
                  for d in range(3)]]
    return client.get("/api/v1/anomalies/M000001", headers=auth())


def feedback(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"?column?": 1}]]
    return client.post("/api/v1/anomalies/M000001/feedback", headers=auth(),
                       json={"outcome": "confirmed", "inspector": "insp-07", "notes": "meter bypassed"})


def wrong_role(request):
    client, _ = _fixtures(request)
    return client.get("/api/v1/anomalies", headers=auth("engineer"))


def bad_outcome(request):
    client, _ = _fixtures(request)
    return client.post("/api/v1/anomalies/M000001/feedback", json={"outcome": "maybe"}, headers=auth())


def unknown_meter(request):
    client, conn = _fixtures(request)
    conn.rows = [[]]
    return client.get("/api/v1/anomalies/M999999", headers=auth())


CALLS = {
    ("get", "/api/v1/anomalies"): anomalies,
    ("get", "/api/v1/anomalies/{meter_id}"): meter_detail,
    ("post", "/api/v1/anomalies/{meter_id}/feedback"): feedback,
}
ERRORS = {"403 wrong role": (403, wrong_role), "422 bad outcome": (422, bad_outcome),
          "404 unknown meter": (404, unknown_meter)}
