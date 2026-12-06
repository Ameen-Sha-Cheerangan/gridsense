"""Operations Agent API (contracts/api/agent.yaml). Thin HTTP layer; the logic is in app/services/triage.py.

Model "rules-2": no LLM yet (extractor rules-2, planner rules-planner-1; versions on every plan). To add one, pass
an LLM-backed extractor and planner to run_triage(): the extractor's output is validated against Extraction, retried
once, then escalated, with the rules as the fallback when the provider is down; the planner's proposals are checked
by code exactly like the rules planner's.
"""
import json
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.db import get_conn
from app.core.security import require_role
from app.services.triage import Complaint, call_service, run_triage

router = APIRouter(tags=["operations"])
Operator = Annotated[dict, Depends(require_role("operator"))]
Cfg = Annotated[Settings, Depends(get_settings)]
DECIDABLE = ("pending_approval", "escalated")      # a human may decide either


class Run(BaseModel):
    run_id: str
    status: Literal["running", "pending_approval", "approved", "rejected", "escalated", "failed"]
    priority_score: float | None


class RunList(BaseModel):
    items: list[Run]


class RunDetail(BaseModel):
    run_id: str
    status: str
    steps: list[dict]
    plan: dict | None
    priority_breakdown: dict | None


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    approved_by: str | None = None
    notes: str | None = None


class Briefing(BaseModel):
    text: str
    sources: list[str]


def _headers(request: Request) -> dict:
    return {"Authorization": request.headers.get("authorization", ""),
            "X-Request-ID": getattr(request.state, "request_id", "")}


def _urls(s: Settings) -> dict:
    return {"forecast": s.forecast_url, "anomaly": s.anomaly_url, "knowledge": s.knowledge_url}


@router.post("/triage", response_model=Run, status_code=202)
def triage(body: Complaint, request: Request, user: Operator, settings: Cfg, conn=Depends(get_conn)):
    run_id = f"RUN-{uuid.uuid4().hex[:10].upper()}"
    out, steps = run_triage(body, conn, _headers(request), _urls(settings))
    conn.execute("""INSERT INTO agent_runs (run_id, complaint_id, status, priority_score, priority_breakdown, plan, model_version)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                 (run_id, body.consumer_ref, out["status"], out["priority_score"],
                  json.dumps(out["priority_breakdown"]), json.dumps(out["plan"], default=str), settings.model_version))
    for s in steps:
        conn.execute("INSERT INTO agent_steps (run_id, step_no, tool, args, result) VALUES (%s, %s, %s, %s, %s)",
                     (run_id, s["step_no"], s["tool"], json.dumps(s["args"]), json.dumps(s["result"], default=str)))
    conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, 'triage', %s, %s, %s)",
                 (user["username"], run_id, getattr(request.state, "request_id", ""),
                  json.dumps({"status": out["status"], "channel": body.channel})))
    return Run(run_id=run_id, status=out["status"], priority_score=out["priority_score"])


@router.get("/runs", response_model=RunList)
def runs(user: Operator, conn=Depends(get_conn), status: str | None = None):
    rows = conn.execute("""SELECT run_id, status, priority_score FROM agent_runs
                           WHERE (%s::text IS NULL OR status = %s)
                           ORDER BY created_at DESC LIMIT 200""", (status, status)).fetchall()
    return RunList(items=[Run(**r) for r in rows])


@router.get("/runs/{run_id}", response_model=RunDetail)
def run_detail(run_id: str, user: Operator, conn=Depends(get_conn)):
    run = conn.execute("SELECT run_id, status, plan, priority_breakdown FROM agent_runs WHERE run_id = %s",
                       (run_id,)).fetchone()
    if run is None:
        raise HTTPException(404, f"run {run_id} not found")
    steps = conn.execute("SELECT step_no, tool, args, result, ts FROM agent_steps WHERE run_id = %s ORDER BY step_no",
                         (run_id,)).fetchall()
    return RunDetail(run_id=run["run_id"], status=run["status"], steps=[dict(s) for s in steps],
                     plan=run["plan"], priority_breakdown=run["priority_breakdown"])


@router.post("/runs/{run_id}/approve", response_model=Run)
def approve(run_id: str, body: Decision, request: Request, user: Operator, conn=Depends(get_conn)):
    """The only path to a side effect. A run is decided once; the ticket id comes from the run (idempotent)."""
    run = conn.execute("SELECT run_id, status, priority_score FROM agent_runs WHERE run_id = %s FOR UPDATE",
                       (run_id,)).fetchone()
    if run is None:
        raise HTTPException(404, f"run {run_id} not found")
    if run["status"] not in DECIDABLE:
        raise HTTPException(409, f"run is already {run['status']}")
    who = body.approved_by or user["username"]
    new = "approved" if body.decision == "approve" else "rejected"
    conn.execute("UPDATE agent_runs SET status = %s WHERE run_id = %s", (new, run_id))
    if new == "approved":
        conn.execute("""INSERT INTO tickets (ticket_id, run_id, priority, status, approved_by)
                        VALUES (%s, %s, %s, 'open', %s) ON CONFLICT (ticket_id) DO NOTHING""",
                     (f"T-{run_id}", run_id, run["priority_score"], who))
    conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, %s, %s, %s, %s)",
                 (who, f"run_{new}", run_id, getattr(request.state, "request_id", ""),
                  json.dumps({"notes": body.notes, "previous_status": run["status"]})))
    return Run(run_id=run_id, status=new, priority_score=run["priority_score"])


@router.post("/briefing", response_model=Briefing)
def briefing(request: Request, user: Operator, settings: Cfg, conn=Depends(get_conn)):
    counts = conn.execute("""SELECT
          (SELECT count(*) FROM agent_runs WHERE status = 'pending_approval') AS pending,
          (SELECT count(*) FROM agent_runs WHERE status = 'escalated')        AS escalated,
          (SELECT count(*) FROM tickets WHERE status = 'open')                AS open_tickets""").fetchone()
    lines = [f"{counts['pending']} plans wait for approval, {counts['escalated']} runs are escalated, "
             f"{counts['open_tickets']} tickets are open."]
    sources = ["agent_runs", "tickets"]
    h = _headers(request)
    fc = call_service("GET", f"{settings.forecast_url}/api/v1/forecast/summary", h)
    if fc["ok"]:
        top = sorted(fc["data"]["items"], key=lambda i: i["peak_kw"], reverse=True)[:3]
        lines.append("Highest expected peaks: " + ", ".join(f"{i['feeder_id']} {i['peak_kw']:.0f} kW" for i in top) + ".")
        sources.append(f"forecast-api ({fc['data']['model_version']})")
    else:
        lines.append("Forecast unavailable: " + fc["limitation"])
    an = call_service("GET", f"{settings.anomaly_url}/api/v1/anomalies", h, params={"top_k": 3})
    if an["ok"]:
        lines.append("Top meters to inspect: " + ", ".join(i["meter_id"] for i in an["data"]["items"]) + ".")
        sources.append(f"anomaly-api ({an['data']['model_version']})")
    else:
        lines.append("Anomaly list unavailable: " + an["limitation"])
    return Briefing(text=" ".join(lines), sources=sources)
