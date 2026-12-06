"""Execution after approval and the degraded modes of A8: a draft ticket at plan time, one dispatch per run behind an
idempotency key, approve with edits, an escalated run when the database is down, read-only calls retried once.
The fake world of the scenario suite (eval/world.py) stands in for the database, so writes can be counted."""
from contextlib import contextmanager

import httpx
import pytest
from psycopg_pool import PoolTimeout

from app.core.db import get_conn, get_conn_or_none
from app.main import app
from app.services import outbox, triage
from app.services.triage import DispatchArgs, call_service, request_dispatch
from eval.world import World
from tests.conftest import auth

APPROVE = {"decision": "approve", "approved_by": "operator"}


@pytest.fixture
def world(client, monkeypatch):
    """A fresh world behind both database dependencies; the other services answer from the world too."""
    w = World()
    app.dependency_overrides[get_conn] = w.conn
    app.dependency_overrides[get_conn_or_none] = w.conn
    monkeypatch.setattr("httpx.request", w.http)
    monkeypatch.setattr(triage, "RETRY_BACKOFF_S", 0)
    return w


def triage_run(client, text="Power cut at Beach Road"):
    r = client.post("/api/v1/triage", json={"text": text}, headers=auth())
    assert r.status_code == 202, r.text
    return r.json()["run_id"]


def effects(w, kind, phase="approval"):
    return [e for e in w.effects if e["kind"] == kind and e["phase"] == phase]


# ---------- draft at plan time, dispatch only after approval ----------
def test_triage_drafts_a_ticket_and_moves_no_crew(client, world):
    rid = triage_run(client)
    ticket = world.tables["tickets"][f"T-{rid}"]
    assert ticket["status"] == "draft" and ticket["crew_id"] == "C19" and "Beach Road" not in ticket["summary"]
    assert "feeder F11" in ticket["summary"] and not world.tables["dispatches"]
    assert all(c["status"] == world.crews_at_start[k]["status"] for k, c in world.crews.items())
    detail = client.get(f"/api/v1/runs/{rid}", headers=auth()).json()
    assert detail["plan"]["ticket_id"] == f"T-{rid}" and detail["steps"][-1]["tool"] == "draft_ticket"


def test_approve_twice_gives_one_dispatch_and_one_crew_status_change(client, world):
    rid = triage_run(client)
    world.phase = "approval"
    first = client.post(f"/api/v1/runs/{rid}/approve", json=APPROVE, headers=auth())
    second = client.post(f"/api/v1/runs/{rid}/approve", json=APPROVE, headers=auth())
    assert first.status_code == 200 and second.status_code == 409
    body = first.json()
    assert body["status"] == "approved" and body["ticket_id"] == f"T-{rid}"
    assert body["dispatch"] == {"idempotency_key": f"dispatch:{rid}", "dispatched": True, "crew_id": "C19",
                                "status": "dispatched"}
    assert len(effects(world, "dispatch")) == 1 and len(effects(world, "crew_status")) == 1
    assert world.crews["C19"]["status"] == "dispatched" and world.tables["tickets"][f"T-{rid}"]["status"] == "open"


def test_a_retried_request_with_the_same_key_gets_the_same_answer(client, world):
    rid = triage_run(client)
    h = {**auth(), "Idempotency-Key": "click-1"}
    a = client.post(f"/api/v1/runs/{rid}/approve", json=APPROVE, headers=h)
    b = client.post(f"/api/v1/runs/{rid}/approve", json=APPROVE, headers=h)
    c = client.post(f"/api/v1/runs/{rid}/approve", json=APPROVE, headers={**auth(), "Idempotency-Key": "other"})
    assert a.status_code == b.status_code == 200 and a.json() == b.json() and c.status_code == 409
    assert len(effects(world, "dispatch", "triage")) == 1 and len(effects(world, "crew_status", "triage")) == 1


def test_request_dispatch_is_idempotent_per_run_whatever_the_crew(world):
    conn = world.conn()
    args = DispatchArgs(run_id="RUN-ABC123", ticket_id="T-RUN-ABC123", crew_id="C19", feeder_id="F11",
                        requested_by="operator")
    first = request_dispatch(conn, args)
    again = request_dispatch(conn, args)
    other = request_dispatch(conn, args.model_copy(update={"crew_id": "C21"}))
    assert first["dispatched"] and not again["dispatched"] and again["replayed"] and not other["dispatched"]
    assert len(world.tables["dispatches"]) == 1 and len(effects(world, "crew_status", "triage")) == 1
    assert world.crews["C21"]["status"] == "available"


def test_a_crew_taken_since_the_plan_is_not_overwritten(client, world):
    rid = triage_run(client)
    world.crews["C19"]["status"] = "busy"
    r = client.post(f"/api/v1/runs/{rid}/approve", json=APPROVE, headers=auth())
    assert r.status_code == 200 and r.json()["dispatch"]["status"] == "crew_unavailable"
    assert world.crews["C19"]["status"] == "busy" and not effects(world, "crew_status", "triage")


def test_reject_cancels_the_draft_and_dispatches_nothing(client, world):
    rid = triage_run(client)
    r = client.post(f"/api/v1/runs/{rid}/approve", json={"decision": "reject", "notes": "duplicate"}, headers=auth())
    assert r.status_code == 200 and r.json()["dispatch"] is None and r.json()["ticket_id"] is None
    assert world.tables["tickets"][f"T-{rid}"]["status"] == "cancelled" and not world.tables["dispatches"]


# ---------- approve with edits ----------
def test_approve_with_edits_changes_the_crew_and_records_the_change(client, world):
    rid = triage_run(client)
    body = {**APPROVE, "edits": {"crew": "C21", "customer_message": "A crew is on the way."}}
    r = client.post(f"/api/v1/runs/{rid}/approve", json=body, headers=auth())
    assert r.status_code == 200 and r.json()["dispatch"]["crew_id"] == "C21"
    approval = client.get(f"/api/v1/runs/{rid}", headers=auth()).json()["plan"]["approval"]
    assert approval["edits"]["crew"] == {"from": "C19", "to": "C21"} and approval["final"]["crew"] == "C21"
    assert world.crews["C21"]["status"] == "dispatched" and world.crews["C19"]["status"] == "available"


@pytest.mark.parametrize("edits,why", [
    ({"crew": "C07"}, "zone"),                            # zone Z2, the feeder is in Z4
    ({"crew": "C24"}, "busy"),
    ({"crew": "C99"}, "does not exist"),
    ({"crew": "C19", "priority": 0}, "priority"),         # priority is computed in code, never edited
    ({"crew": "all"}, "crew"),
    ({"action": "dispatch_all"}, "action"),
])
def test_edits_are_checked_before_anything_is_written(client, world, edits, why):
    rid = triage_run(client)
    r = client.post(f"/api/v1/runs/{rid}/approve", json={**APPROVE, "edits": edits}, headers=auth())
    assert r.status_code == 422 and why in r.json()["message"]
    assert client.get(f"/api/v1/runs/{rid}", headers=auth()).json()["status"] == "pending_approval"
    assert not world.tables["dispatches"] and world.tables["tickets"][f"T-{rid}"]["status"] == "draft"


def test_edits_with_a_reject_are_refused(client, world):
    rid = triage_run(client)
    r = client.post(f"/api/v1/runs/{rid}/approve", json={"decision": "reject", "edits": {"crew": "C21"}},
                    headers=auth())
    assert r.status_code == 422


def test_approve_without_dispatch_opens_the_ticket_only(client, world):
    rid = triage_run(client)
    r = client.post(f"/api/v1/runs/{rid}/approve", json={**APPROVE, "edits": {"action": "no_dispatch"}},
                    headers=auth())
    assert r.status_code == 200 and r.json()["dispatch"] is None and not world.tables["dispatches"]
    assert world.tables["tickets"][f"T-{rid}"]["status"] == "open"


def test_a_human_may_dispatch_on_an_escalated_hazard(client, world):
    rid = triage_run(client, "Sparks and smoke from the pole at Silk Lane")
    assert client.get(f"/api/v1/runs/{rid}", headers=auth()).json()["status"] == "escalated"
    r = client.post(f"/api/v1/runs/{rid}/approve", json={**APPROVE, "edits": {"action": "dispatch", "crew": "C21"}},
                    headers=auth())
    assert r.status_code == 200 and r.json()["dispatch"]["dispatched"]


# ---------- degraded: database and operations tables down ----------
class DownPool:
    def getconn(self, timeout=None):
        raise PoolTimeout("couldn't get a connection after 2.00 sec")

    @contextmanager
    def connection(self, timeout=None):
        raise PoolTimeout("couldn't get a connection after 5.00 sec")
        yield

    def close(self):
        pass


def test_database_down_gives_an_escalated_run_not_a_503(client, world):
    app.dependency_overrides.pop(get_conn_or_none)
    app.dependency_overrides.pop(get_conn)
    up = app.state.pool
    app.state.pool = DownPool()
    try:
        r = client.post("/api/v1/triage", json={"text": "No power at Beach Road"}, headers=auth())
        assert r.status_code == 202 and r.json()["status"] == "escalated"
        rid = r.json()["run_id"]
        detail = client.get(f"/api/v1/runs/{rid}", headers=auth()).json()       # kept, still readable
        assert "operations tables" in detail["plan"]["reason"] and detail["plan"]["feeder_id"] is None
        assert [s["tool"] for s in detail["steps"]] == ["extract"] and outbox.pending() == 1
        assert client.get("/api/v1/runs", headers=auth()).status_code == 503    # the list needs the database
    finally:
        app.state.pool = up
    app.dependency_overrides[get_conn] = world.conn                              # the database is back
    client.get("/api/v1/runs", headers=auth())
    assert rid in world.tables["agent_runs"] and outbox.pending() == 0
    assert world.tables["agent_runs"][rid]["status"] == "escalated"


def test_operations_tables_failing_mid_run_stop_and_escalate(client, world):
    world.ops_down = True
    rid = triage_run(client)
    detail = client.get(f"/api/v1/runs/{rid}", headers=auth()).json()
    assert detail["status"] == "escalated" and "feeder status not guessed" in detail["plan"]["reason"]
    assert detail["steps"][-1]["tool"] == "locate_feeder"
    assert detail["steps"][-1]["result"]["ok"] is False and f"T-{rid}" not in world.tables["tickets"]


def test_knowledge_down_recommends_a_manual_lookup(client, world):
    world.down.add("knowledge")
    rid = triage_run(client)
    plan = client.get(f"/api/v1/runs/{rid}", headers=auth()).json()["plan"]
    assert plan["procedure"] is None and any("manually" in n for n in plan["notes"])


# ---------- read-only calls are retried once ----------
class Flaky:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def __call__(self, method, url, **kw):
        self.calls += 1
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return httpx.Response(a, json={"ok": a}, request=httpx.Request(method, url))


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(triage, "RETRY_BACKOFF_S", 0)


@pytest.mark.parametrize("method,retry,answers,ok,calls", [
    ("GET", None, [httpx.ConnectError("refused"), 200], True, 2),     # a GET is retried once
    ("GET", None, [httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow")], False, 2),
    ("GET", None, [503, 200], True, 2),
    ("GET", None, [404], False, 1),                                    # a 4xx is an answer, not a glitch
    ("POST", None, [httpx.ConnectError("refused"), 200], False, 1),    # a POST is not retried by default
    ("POST", True, [httpx.ReadTimeout("slow"), 200], True, 2),         # unless it is read-only (Knowledge ask)
])
def test_read_only_calls_are_retried_once(monkeypatch, no_wait, method, retry, answers, ok, calls):
    fake = Flaky(*answers)
    monkeypatch.setattr("httpx.request", fake)
    r = call_service(method, "http://svc/x", {}, retry=retry)
    assert r["ok"] is ok and fake.calls == calls and r["attempts"] == calls


def test_a_retried_tool_says_so_in_the_trace(client, world):
    world.fail_once.add("forecast")
    rid = triage_run(client)
    steps = client.get(f"/api/v1/runs/{rid}", headers=auth()).json()["steps"]
    fc = next(s for s in steps if s["tool"] == "forecast")
    assert fc["result"]["ok"] and fc["result"]["retried"] is True
