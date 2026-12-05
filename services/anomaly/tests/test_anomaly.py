from app.api.v1.routes import robust_z, score_meters
from tests.conftest import auth


def rows():
    base = [{"meter_id": f"M{i:06d}", "category": "household", "feeder_id": "F01",
             "daily_kwh": 8.0 + (i % 5) * 0.2, "zero_share": 0.0, "night_day_ratio": 0.5} for i in range(20)]
    base.append({"meter_id": "M999999", "category": "household", "feeder_id": "F01",
                 "daily_kwh": 1.0, "zero_share": 0.4, "night_day_ratio": 0.5})
    return base


def test_robust_z_flags_low_user():
    assert robust_z(1.0, [8, 8.2, 8.4, 8.6, 8.8, 1.0]) < -2


def test_suspicious_meter_ranks_first_with_reasons():
    top = score_meters(rows())[0]
    assert top["meter_id"] == "M999999" and top["rank"] == 1
    assert any("zero" in r for r in top["reasons"])


def test_list_endpoint(client, conn, monkeypatch):
    monkeypatch.setattr('app.api.v1.routes._cache', {'at': 0.0, 'rows': None})
    conn.rows = [[], rows()]          # no batch run yet -> live baseline
    r = client.get("/api/v1/anomalies?top_k=3", headers=auth())
    assert r.status_code == 200
    body = r.json()
    assert len(body["items"]) == 3 and body["items"][0]["meter_id"] == "M999999"


def test_feedback_unknown_meter_is_404(client, conn):
    conn.rows = [[]]
    r = client.post("/api/v1/anomalies/M1/feedback", json={"outcome": "confirmed"}, headers=auth())
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_feedback_bad_outcome_is_422(client):
    r = client.post("/api/v1/anomalies/M1/feedback", json={"outcome": "maybe"}, headers=auth())
    assert r.status_code == 422


def test_list_serves_latest_batch_run(client, conn):
    from datetime import datetime, timezone
    conn.rows = [[{"meter_id": "M000001", "score": 0.99, "rank": 1, "reasons": ["many hours read zero"],
                   "model_version": "anomaly-detector-v2", "run_id": "AN-1", "scored_at": datetime.now(timezone.utc),
                   "feeder_id": "F01"}]]
    body = client.get("/api/v1/anomalies?top_k=5", headers=auth()).json()
    assert body["model_version"] == "anomaly-detector-v2" and body["items"][0]["run_id"] == "AN-1"


def test_only_admin_starts_batch(client):
    assert client.post("/api/v1/anomalies/runs", headers=auth("operator")).status_code == 403
