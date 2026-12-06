"""Calls used by tests/test_contract.py: one per operation with a JSON success body, and a few failures whose body
must be the error envelope. Each call takes pytest's `request` and returns the response."""
from datetime import datetime, timezone

from app.api.v1 import routes
from app.core.db import get_conn, get_conn_or_none
from app.main import app
from app.services import triage
from tests.conftest import auth

PUBLIC: set[str] = set()                     # /api/ paths that need no token
T0 = datetime(2026, 9, 1, 6, 30, tzinfo=timezone.utc)
DOWN = {"ok": False, "limitation": "ConnectError"}


class TriageConn:
    """Answers by query text, so the agent's tool order can change without breaking the contract test."""
    def execute(self, sql, params=None):
        self.sql = sql
        return self

    def fetchone(self):
        if "agent_runs" in self.sql:
            return {"n": 0}
        if "FROM feeders f" in self.sql:
            return {"zone": "Z4", "areas": "Beach Road; Church Street", "customers": 50}
        return None

    def fetchall(self):
        if "FROM feeders" in self.sql:
            return [{"feeder_id": "F11", "areas": "Beach Road; Church Street"}]
        return [{"crew_id": "C10", "skill": "line"}]


def _fixtures(request):
    return request.getfixturevalue("client"), request.getfixturevalue("conn")


def _triage(request, text):
    client, _ = _fixtures(request)
    request.getfixturevalue("monkeypatch").setattr(triage, "call_service", lambda *a, **k: DOWN)
    app.dependency_overrides[get_conn] = lambda: TriageConn()       # the client fixture clears overrides
    app.dependency_overrides[get_conn_or_none] = lambda: TriageConn()
    return client.post("/api/v1/triage", headers=auth(),
                       json={"text": text, "consumer_ref": "C-1042", "area_text": "Beach Road", "channel": "sms"})


def triage_outage(request):
    return _triage(request, "Power cut at Beach Road for 2 hours")


def triage_hazard(request):
    return _triage(request, "Sparks and smoke from the pole at Beach Road")


def runs(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"run_id": "RUN-7F3A9C21B0", "status": "pending_approval", "priority_score": 7.4},
                  {"run_id": "RUN-11D0E4A9C2", "status": "escalated", "priority_score": 9.1}]]
    return client.get("/api/v1/runs?status=pending_approval", headers=auth())


def run_detail(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"run_id": "RUN-7F3A9C21B0", "status": "pending_approval",
                   "plan": {"action": "dispatch_crew", "crew_id": "C10"},
                   "priority_breakdown": {"hours": {"value": 2, "weight": 1.0}}}],
                 [{"step_no": 1, "tool": "extract", "args": {"text": "Power cut at Beach Road"},
                   "result": {"category": "outage_feeder"}, "ts": T0}]]
    return client.get("/api/v1/runs/RUN-7F3A9C21B0", headers=auth())


def approve(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"run_id": "RUN-7F3A9C21B0", "status": "pending_approval", "priority_score": 7.4}]]
    return client.post("/api/v1/runs/RUN-7F3A9C21B0/approve", headers=auth(),
                       json={"decision": "approve", "approved_by": "operator", "notes": "crew C10 is closest"})


def approve_with_edits(request):
    """Approval with a changed crew: the crew is checked, the ticket opened and the crew dispatched once."""
    client, conn = _fixtures(request)
    plan = {"action": "dispatch", "feeder_id": "F11", "crew": "C19", "category": "outage_feeder"}
    conn.rows = [[{"run_id": "RUN-7F3A9C21B0", "status": "pending_approval", "priority_score": 7.4, "plan": plan}],
                 [{"crew_id": "C21", "zone": "Z4", "skill": "transformer", "status": "available"}],
                 [{"zone": "Z4"}],
                 [],                                                         # ticket opened
                 [{"idempotency_key": "dispatch:RUN-7F3A9C21B0"}],           # dispatch row inserted
                 [{}]]                                                       # one crew status changed
    return client.post("/api/v1/runs/RUN-7F3A9C21B0/approve", headers={**auth(), "Idempotency-Key": "click-1"},
                       json={"decision": "approve", "approved_by": "operator",
                             "edits": {"crew": "C21", "customer_message": "A crew is on the way."}})


def briefing(request):
    client, conn = _fixtures(request)
    conn.rows = [[{"pending": 2, "escalated": 1, "open_tickets": 3}]]
    data = {"forecast/summary": {"items": [{"feeder_id": "F01", "peak_kw": 812.0}], "model_version": "fc-v2"},
            "anomalies": {"items": [{"meter_id": "M000001"}], "model_version": "an-v2"}}
    request.getfixturevalue("monkeypatch").setattr(
        routes, "call_service",
        lambda method, url, h, **k: {"ok": True, "data": next(v for p, v in data.items() if url.endswith(p))})
    return client.post("/api/v1/briefing", headers=auth())


def wrong_role(request):
    client, _ = _fixtures(request)
    return client.get("/api/v1/runs", headers=auth("engineer"))


def bad_decision(request):
    client, _ = _fixtures(request)
    return client.post("/api/v1/runs/RUN-1/approve", json={"decision": "maybe"}, headers=auth())


def unknown_run(request):
    client, conn = _fixtures(request)
    conn.rows = [[]]
    return client.get("/api/v1/runs/RUN-NOPE", headers=auth())


CALLS = {
    ("post", "/api/v1/triage"): [triage_outage, triage_hazard],
    ("get", "/api/v1/runs"): runs,
    ("get", "/api/v1/runs/{run_id}"): run_detail,
    ("post", "/api/v1/runs/{run_id}/approve"): [approve, approve_with_edits],
    ("post", "/api/v1/briefing"): briefing,
}
ERRORS = {"403 wrong role": (403, wrong_role), "422 bad decision": (422, bad_decision),
          "404 unknown run": (404, unknown_run)}
