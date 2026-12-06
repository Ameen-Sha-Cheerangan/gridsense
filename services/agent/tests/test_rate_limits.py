"""Per-user rate limits on triage and approve (decision record 0015)."""
from app.core.ratelimit import RateLimiter
from app.services import triage
from tests.conftest import auth

DOWN = {"ok": False, "limitation": "ConnectError"}
BODY = {"text": "I want to know why my bill is so high this month"}      # billing: no feeder, no tools


def test_window_slides():
    now = [0.0]
    lim = RateLimiter(2, clock=lambda: now[0])
    assert lim.hit("a") == 0 and lim.hit("a") == 0
    assert lim.hit("a") == 60.0                       # third call in the same minute: wait for the oldest to expire
    assert lim.hit("b") == 0                          # another user has their own count
    now[0] = 59.0
    assert lim.hit("a") == 1.0                        # a refused call is not counted
    now[0] = 60.0
    assert lim.hit("a") == 0                          # the first call left the window


def test_triage_burst_gets_429_and_others_are_unaffected(client, monkeypatch):
    monkeypatch.setattr(triage, "call_service", lambda *a, **k: DOWN)
    client.app.state.limits["triage"] = RateLimiter(3)
    codes = [client.post("/api/v1/triage", json=BODY, headers=auth(user="ann")).status_code for _ in range(4)]
    assert codes == [202, 202, 202, 429]
    r = client.post("/api/v1/triage", json=BODY, headers=auth(user="ann"))
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"
    assert set(r.json()) == {"code", "message", "request_id"} and 0 < int(r.headers["Retry-After"]) <= 60
    assert client.post("/api/v1/triage", json=BODY, headers=auth(user="ben")).status_code == 202
    assert client.post("/api/v1/triage", json=BODY, headers=auth(user="ann")).status_code == 429   # a new login


def test_approve_is_limited_and_role_failures_are_not_counted(client, conn):
    client.app.state.limits["approve"] = RateLimiter(1)
    for _ in range(3):                                # 403 before the count
        assert client.post("/api/v1/runs/RUN-1/approve", json={"decision": "reject"},
                           headers=auth("engineer", user="ann")).status_code == 403
    conn.rows = [[]]                                  # unknown run: 404, but the call was made and counted
    assert client.post("/api/v1/runs/RUN-1/approve", json={"decision": "reject"}, headers=auth(user="ann")).status_code == 404
    r = client.post("/api/v1/runs/RUN-1/approve", json={"decision": "reject"}, headers=auth(user="ann"))
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"


def test_default_limits(client):
    assert client.app.state.limits["triage"].limit == 10
    assert client.app.state.limits["approve"].limit == 30
