from datetime import datetime, timedelta, timezone

from app.api.v1.routes import predict, rmse, wape
from tests.conftest import auth

T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


def history(days=14):
    return [{"ts_start": T0 + timedelta(hours=h), "load_kw": 100.0 + (h % 24)} for h in range(days * 24)]


def test_predict_repeats_last_week():
    hist = {r["ts_start"]: r["load_kw"] for r in history()}
    last = max(hist)
    pts = predict(hist, last, 24)
    assert len(pts) == 24
    assert pts[0] == (last + timedelta(hours=1), hist[last + timedelta(hours=1) - timedelta(days=7)])


def test_predict_skips_missing_history():
    assert predict({}, T0, 24) == []


def test_metrics():
    assert wape([10, 10], [9, 11]) == 0.1
    assert rmse([1, 1], [1, 1]) == 0
    assert wape([], []) is None


def test_forecast_endpoint(client, conn):
    conn.rows = [history()]
    r = client.get("/api/v1/forecast/f01?horizon=6", headers=auth())
    assert r.status_code == 200
    body = r.json()
    assert body["feeder_id"] == "F01" and len(body["points"]) == 6


def test_unknown_feeder_is_404(client, conn):
    conn.rows = [[]]
    assert client.get("/api/v1/forecast/F99", headers=auth()).status_code == 404


def test_engineer_cannot_read_forecast(client):
    assert client.get("/api/v1/forecast/F01", headers=auth("engineer")).status_code == 403
