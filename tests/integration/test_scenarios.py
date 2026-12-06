"""End-to-end scenarios against the running stack (brief Figure 7, integration stage).

Run:  docker compose up -d  &&  python -m pytest tests/integration -q
Env:  GATEWAY_URL (default http://localhost:8080), DEMO_PASSWORD (read from .env when not set).
Scenarios 5 and 6 (one service, then the database, stopped) need Docker on the host and are opt-in:
INTEGRATION_DEGRADED=1. Scenario 4b counts dispatches in Postgres when Docker is available.
"""
import os
import subprocess
import time
import uuid
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
G = os.environ.get("GATEWAY_URL", "http://localhost:8080").rstrip("/") + "/api/v1"


COMPOSE = ["docker", "compose", "-f", str(ROOT / "compose.yaml")]


def psql(sql: str) -> str | None:
    """One value from the database through the db container, or None when Docker is not available."""
    try:
        r = subprocess.run(COMPOSE + ["exec", "-T", "db", "psql", "-U", "postgres", "-d", "gridsense", "-tAc", sql],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _password() -> str:
    if os.environ.get("DEMO_PASSWORD"):
        return os.environ["DEMO_PASSWORD"]
    env = ROOT / ".env"
    for line in env.read_text().splitlines() if env.exists() else []:
        if line.startswith("DEMO_PASSWORD="):
            return line.split("=", 1)[1].strip()
    return "gridsense"


@pytest.fixture(scope="session")
def http():
    c = httpx.Client(timeout=60)
    try:
        c.get(G.rsplit("/api/v1", 1)[0] + "/health").raise_for_status()
    except httpx.HTTPError:
        pytest.skip("stack not running")
    yield c
    c.close()


@pytest.fixture(scope="session")
def login(http):
    cache = {}

    def get(role: str) -> dict:
        if role not in cache:
            r = http.post(f"{G}/auth/login", json={"username": role, "password": _password()})
            r.raise_for_status()
            cache[role] = {"Authorization": f"Bearer {r.json()['access_token']}"}
        return cache[role]
    return get


def test_errors_share_one_envelope(http):
    body = http.get(f"{G}/anomalies").json()
    assert set(body) >= {"code", "message", "request_id"}


def test_roles_are_enforced(http, login):
    assert http.get(f"{G}/platform/models", headers=login("operator")).status_code == 403


def test_1_loaded_data_reaches_the_forecast(http, login):
    status = http.get(f"{G}/platform/pipeline-status", headers=login("admin")).json()
    assert status["runs"] and status["runs"][0]["status"] == "success"
    summary = http.get(f"{G}/forecast/summary", headers=login("planner")).json()
    feeders = summary.get("items") or summary.get("feeders")
    assert feeders, summary
    fid = feeders[0]["feeder_id"]
    fc = http.get(f"{G}/forecast/{fid}", headers=login("planner")).json()
    assert len(fc["points"]) >= 24


def test_1b_every_model_has_a_champion_without_training(http, login):
    """First start registers a stand-in champion that needs no training for a model that has none (no model is
    trained by compose up, the scheduler or CI); an imported trained model may have replaced it since."""
    models = {m["name"]: m for m in http.get(f"{G}/platform/models", headers=login("admin")).json()["models"]}
    assert {"load-forecaster", "anomaly-detector"} <= set(models), models
    assert all(models[n]["champion"] for n in ("load-forecaster", "anomaly-detector")), models
    if os.environ.get("INTEGRATION_FRESH_STACK"):          # CI: a fresh stack has only the stand-ins
        assert all(models[n]["champion_standin"] for n in ("load-forecaster", "anomaly-detector")), models


def test_2_inspection_outcome_becomes_a_label(http, login):
    h = login("operator")
    top = http.get(f"{G}/anomalies", params={"limit": 5}, headers=h).json()["items"]
    assert top and top[0].get("reasons")              # the strongest case always says why
    r = http.post(f"{G}/anomalies/{top[-1]['meter_id']}/feedback", headers=h,
                  json={"outcome": "no_issue", "inspector": "integration-test", "notes": "automated scenario 2"})
    assert r.status_code == 201 and r.json()["inspection_id"]


def test_3_knowledge_cites_and_refuses(http, login):
    h = login("engineer")
    ok = http.post(f"{G}/ask", headers=h, json={"question": "How many complaints from one feeder count as a cluster?"}).json()
    assert not ok["refused"] and ok["citations"]
    no = http.post(f"{G}/ask", headers=h, json={"question": "Who won the football world cup in 2022?"}).json()
    assert no["refused"] and not no["citations"]


def test_4_triage_approve_ticket_audit(http, login):
    h = login("operator")
    text = f"No power in our house since morning, ref {uuid.uuid4().hex[:6]}, meter seems dead"
    run = http.post(f"{G}/triage", headers=h, json={"text": text, "channel": "app"})
    assert run.status_code == 202
    rid = run.json()["run_id"]
    for _ in range(20):
        detail = http.get(f"{G}/runs/{rid}", headers=h).json()
        if detail["status"] != "running":
            break
        time.sleep(1)
    assert detail["status"] in ("pending_approval", "escalated") and detail["steps"]
    approved = http.post(f"{G}/runs/{rid}/approve", headers=h, json={"decision": "approve", "approved_by": "integration-test"})
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    again = http.post(f"{G}/runs/{rid}/approve", headers=h, json={"decision": "approve", "approved_by": "integration-test"})
    assert again.status_code == 409                       # one decision, one ticket


def test_4b_approving_twice_dispatches_once(http, login):
    """Approve with a retried click: one dispatch, one crew status change, the same answer for the same key."""
    h = login("operator")
    rid = http.post(f"{G}/triage", headers=h, json={"text": "No power in the whole street, Temple Road",
                                                    "channel": "app"}).json()["run_id"]
    detail = http.get(f"{G}/runs/{rid}", headers=h).json()
    free = next((s["result"]["available_crews"] for s in detail["steps"] if s["tool"] == "context"), [])
    if not free:
        pytest.skip("no free crew left in zone Z1 (crews are reset by the next pipeline run)")
    assert detail["plan"]["ticket_id"] == f"T-{rid}"                    # drafted at plan time
    body = {"decision": "approve", "approved_by": "integration-test", "edits": {"action": "dispatch", "crew": free[0]}}
    key = {**h, "Idempotency-Key": f"it-{rid}"}
    first = http.post(f"{G}/runs/{rid}/approve", headers=key, json=body)
    again = http.post(f"{G}/runs/{rid}/approve", headers=key, json=body)
    other = http.post(f"{G}/runs/{rid}/approve", headers=h, json=body)
    assert first.status_code == 200 and first.json()["dispatch"]["dispatched"] is True, first.text
    assert again.status_code == 200 and again.json() == first.json()
    assert other.status_code == 409
    counts = psql(f"SELECT (SELECT count(*) FROM dispatches WHERE run_id = '{rid}') || ',' || "
                  f"(SELECT count(*) FROM audit_log WHERE object = '{rid}' AND action = 'dispatch_requested') || ',' || "
                  f"(SELECT status FROM crews WHERE crew_id = '{free[0]}') || ',' || "
                  f"(SELECT status FROM tickets WHERE ticket_id = 'T-{rid}')")
    if counts is not None:
        assert counts == "1,1,dispatched,open", counts


def test_rate_limit_is_per_user(http, login):
    """A burst of triages from one user gets 429 after the limit (10 a minute, decision record 0015); another user
    is not affected. The burst is sent as admin so the operator's own count stays low."""
    burst, h = login("admin"), {"text": "Why is my bill so high this month?", "channel": "app"}
    codes = []
    for _ in range(11):
        codes.append(http.post(f"{G}/triage", headers=burst, json=h).status_code)
        if codes[-1] != 202:
            break
    assert codes[-1] == 429 and set(codes[:-1]) == {202}, codes
    r = http.post(f"{G}/triage", headers=burst, json=h)
    assert r.status_code == 429 and r.json()["code"] == "rate_limited" and r.headers.get("Retry-After"), r.text
    assert http.post(f"{G}/triage", headers=login("operator"), json=h).status_code == 202


@pytest.mark.skipif(os.environ.get("INTEGRATION_DEGRADED") != "1", reason="set INTEGRATION_DEGRADED=1 to stop a container")
def test_5_agent_degrades_when_forecast_is_down(http, login):
    compose = ["docker", "compose", "-f", str(ROOT / "compose.yaml")]
    subprocess.run(compose + ["stop", "forecast-api"], check=True)
    try:
        h = login("operator")
        rid = http.post(f"{G}/triage", headers=h, json={"text": "Voltage keeps fluctuating and lights flicker, meter M000346", "channel": "app"}).json()["run_id"]
        detail = http.get(f"{G}/runs/{rid}", headers=h).json()
        assert detail["status"] in ("pending_approval", "escalated")          # still answers, does not crash
        forecast = [s for s in detail["steps"] if s["tool"] == "forecast"]
        assert forecast and forecast[0]["result"]["ok"] is False, forecast   # the gap is recorded, not hidden
    finally:
        subprocess.run(compose + ["start", "forecast-api"], check=True)


@pytest.mark.skipif(os.environ.get("INTEGRATION_DEGRADED") != "1", reason="set INTEGRATION_DEGRADED=1 to stop a container")
def test_6_database_down_gives_an_escalated_run(http, login):
    """Operations tables down: stop and escalate, never guess, never a 503 for the complaint (brief 8.5). Last on
    purpose: it stops the database for every service."""
    h = login("operator")                                     # the token is checked in each service, no database
    subprocess.run(COMPOSE + ["stop", "db"], check=True)
    try:
        r = http.post(f"{G}/triage", headers=h, json={"text": "No power at Beach Road", "channel": "app"})
        assert r.status_code == 202 and r.json()["status"] == "escalated", r.text
        rid = r.json()["run_id"]
        plan = http.get(f"{G}/runs/{rid}", headers=h).json()["plan"]
        assert "operations tables" in plan["reason"] and plan["feeder_id"] is None
    finally:
        subprocess.run(COMPOSE + ["start", "db"], check=True)
    for _ in range(60):                                       # the database is back: the kept run gets stored
        if http.get(f"{G}/runs", headers=h).status_code == 200:
            break
        time.sleep(2)
    stored = psql(f"SELECT status FROM agent_runs WHERE run_id = '{rid}'")
    assert stored == "escalated", stored
