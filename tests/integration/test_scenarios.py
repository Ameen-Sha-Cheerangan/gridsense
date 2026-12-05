"""End-to-end scenarios against the running stack (brief Figure 7, integration stage).

Run:  docker compose up -d  &&  python -m pytest tests/integration -q
Env:  GATEWAY_URL (default http://localhost:8080), DEMO_PASSWORD (read from .env when not set).
Scenario 5 (one service stopped) needs Docker on the host and is opt-in: INTEGRATION_DEGRADED=1.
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
