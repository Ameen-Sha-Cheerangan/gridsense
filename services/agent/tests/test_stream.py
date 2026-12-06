"""GET /runs/{id}/stream: the stored trace as server-sent events (A15)."""
import json
from datetime import datetime, timezone

from app.core.db import get_conn_or_none
from app.main import app
from app.services import outbox
from tests.conftest import auth

T0 = datetime(2026, 9, 1, 6, 0, tzinfo=timezone.utc)
RUN = {"run_id": "RUN-1", "status": "pending_approval", "plan": {"action": "dispatch", "feeder_id": "F11"},
       "priority_breakdown": {"hours": {"value": 2, "weight": 1.0}}}
STEPS = [{"step_no": 1, "tool": "extract", "args": {"text": "No power"}, "result": {"category": "outage_feeder"}, "ts": T0},
         {"step_no": 2, "tool": "locate_feeder", "args": {"area_text": "Beach Road"}, "result": {"feeder_id": "F11"},
          "ts": T0}]


def events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        name, data = block.split("\n")
        assert name.startswith("event: ") and data.startswith("data: ")
        out.append((name[7:], json.loads(data[6:])))
    return out


def test_stream_sends_each_step_in_order_then_done(client, conn):
    conn.rows = [[RUN], STEPS]
    r = client.get("/api/v1/runs/RUN-1/stream", headers=auth())
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = events(r.text)
    assert [n for n, _ in ev] == ["step", "step", "done"]
    assert [d["tool"] for _, d in ev[:2]] == ["extract", "locate_feeder"] and ev[0][1]["ts"] == "2026-09-01T06:00:00Z"
    assert ev[-1][1] == {"run_id": "RUN-1", "status": "pending_approval", "plan": RUN["plan"],
                         "priority_breakdown": RUN["priority_breakdown"]}


def test_stream_matches_the_run_detail(client, conn):
    conn.rows = [[RUN], STEPS, [RUN], STEPS]
    detail = client.get("/api/v1/runs/RUN-1", headers=auth()).json()
    streamed = events(client.get("/api/v1/runs/RUN-1/stream", headers=auth()).text)
    assert [d for n, d in streamed if n == "step"] == detail["steps"]


def test_unknown_run_is_a_404_envelope_not_a_stream(client, conn):
    conn.rows = [[]]
    r = client.get("/api/v1/runs/RUN-NOPE/stream", headers=auth())
    assert r.status_code == 404 and set(r.json()) == {"code", "message", "request_id"}


def test_wrong_role_is_refused(client):
    assert client.get("/api/v1/runs/RUN-1/stream", headers=auth("engineer")).status_code == 403


def test_a_run_kept_while_the_database_was_down_streams_too(client, conn):
    outbox.keep({"run": {**RUN, "complaint_id": None, "priority_score": None, "model_version": "x"},
                 "steps": [{**STEPS[0], "ts": T0.isoformat()}], "audit": {}})
    app.dependency_overrides[get_conn_or_none] = lambda: None
    ev = events(client.get("/api/v1/runs/RUN-1/stream", headers=auth()).text)
    assert [n for n, _ in ev] == ["step", "done"] and ev[-1][1]["status"] == "pending_approval"
