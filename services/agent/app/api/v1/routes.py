"""Operations Agent API (contracts/api/agent.yaml). Thin HTTP layer; the logic is in app/services/triage.py.

Extraction and planning: with LLM_API_KEY set, a language model (app/core/llm.py, decision record 0013) extracts
(LLMExtractor) and proposes the next tool (LLMPlanner); the rules take over when it is down, or when its extraction
fails validation twice, and code checks every proposal as before. With no key, the rules
extractor (rules-2) and planner (rules-planner-1) run, as before. The versions used are on every plan.

Side effects (decision record 0008): triage drafts a ticket; only POST /runs/{id}/approve opens it and, for a
dispatch, calls request_dispatch() once per run. With the database down, triage still answers with an escalated run,
kept in app.services.outbox until it can be stored.
"""
import json
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings, get_settings
from app.core.db import get_conn, get_conn_or_none
from app.core.ratelimit import limited
from app.core.security import require_role
from app.services import outbox
from app.services.planner import LLMPlanner
from app.services.triage import Complaint, DispatchArgs, LLMExtractor, call_service, request_dispatch, run_triage

router = APIRouter(tags=["operations"])
Operator = Annotated[dict, Depends(require_role("operator"))]
# The same role check, then one call counted against the user's limit (429 over it, decision record 0015)
TriageCaller = Annotated[dict, Depends(limited("triage", "operator"))]
Approver = Annotated[dict, Depends(limited("approve", "operator"))]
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


class Edits(BaseModel):
    """What an approver may change in the plan. Checked by code: a crew must exist, be available and work in the
    feeder's zone; priority is never edited (it is computed)."""
    model_config = ConfigDict(extra="forbid")

    action: Literal["dispatch", "link_to_outage", "no_dispatch"] | None = None
    crew: str | None = Field(default=None, pattern=r"^C\d{2}$")
    customer_message: str | None = Field(default=None, min_length=1, max_length=500)


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    approved_by: str | None = None
    notes: str | None = None
    edits: Edits | None = None


class DecisionResult(Run):
    ticket_id: str | None = None
    dispatch: dict | None = None


class Briefing(BaseModel):
    text: str
    sources: list[str]


def _headers(request: Request) -> dict:
    return {"Authorization": request.headers.get("authorization", ""),
            "X-Request-ID": getattr(request.state, "request_id", "")}


def _urls(s: Settings) -> dict:
    return {"forecast": s.forecast_url, "anomaly": s.anomaly_url, "knowledge": s.knowledge_url}


def _models(request: Request) -> dict:
    """The language-model extractor and planner when a key is configured; nothing (the rules) otherwise."""
    llm = getattr(request.app.state, "llm", None)
    if llm is None or not llm.configured:
        return {}
    return {"extractor": LLMExtractor(llm), "planner": LLMPlanner(llm)}


def _store(conn, item: dict) -> None:
    """Write one run, its steps and its audit entry."""
    r = item["run"]
    conn.execute("""INSERT INTO agent_runs (run_id, complaint_id, status, priority_score, priority_breakdown, plan, model_version)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                 (r["run_id"], r["complaint_id"], r["status"], r["priority_score"],
                  json.dumps(r["priority_breakdown"]), json.dumps(r["plan"], default=str), r["model_version"]))
    for s in item["steps"]:
        conn.execute("INSERT INTO agent_steps (run_id, step_no, tool, args, result) VALUES (%s, %s, %s, %s, %s)",
                     (r["run_id"], s["step_no"], s["tool"], json.dumps(s["args"]), json.dumps(s["result"], default=str)))
    a = item["audit"]
    conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, 'triage', %s, %s, %s)",
                 (a["actor"], r["run_id"], a["request_id"], json.dumps(a["detail"])))


def _commit(conn) -> None:
    if hasattr(conn, "commit"):
        conn.commit()


def _flush(conn) -> None:
    """Store runs kept while the database was down, now that it answers."""
    if conn is not None and outbox.pending():
        with suppress(psycopg.Error):
            outbox.flush(conn, _store)
            _commit(conn)


@router.post("/triage", response_model=Run, status_code=202)
def triage(body: Complaint, request: Request, user: TriageCaller, settings: Cfg, conn=Depends(get_conn_or_none)):
    _flush(conn)
    run_id = f"RUN-{uuid.uuid4().hex[:10].upper()}"
    out, steps = run_triage(body, conn, _headers(request), _urls(settings), run_id=run_id, **_models(request))
    item = {"run": {"run_id": run_id, "complaint_id": body.consumer_ref, "status": out["status"],
                    "priority_score": out["priority_score"], "priority_breakdown": out["priority_breakdown"],
                    "plan": out["plan"], "model_version": settings.model_version},
            "steps": steps,
            "audit": {"actor": user["username"], "request_id": getattr(request.state, "request_id", ""),
                      "detail": {"status": out["status"], "channel": body.channel}}}
    stored = False
    if conn is not None:
        try:
            if out.get("ops_error") and hasattr(conn, "rollback"):
                conn.rollback()                       # the failed query aborted the transaction
            _store(conn, item)
            _commit(conn)
            stored = True
        except psycopg.Error:
            with suppress(psycopg.Error):
                conn.rollback()
    if not stored:                                    # database down: still answer, keep the run, store it later
        outbox.keep(item)
    return Run(run_id=run_id, status=out["status"], priority_score=out["priority_score"])


@router.get("/runs", response_model=RunList)
def runs(user: Operator, conn=Depends(get_conn), status: str | None = None):
    _flush(conn)
    rows = conn.execute("""SELECT run_id, status, priority_score FROM agent_runs
                           WHERE (%s::text IS NULL OR status = %s)
                           ORDER BY created_at DESC LIMIT 200""", (status, status)).fetchall()
    return RunList(items=[Run(**r) for r in rows])


@router.get("/runs/{run_id}", response_model=RunDetail)
def run_detail(run_id: str, user: Operator, conn=Depends(get_conn_or_none)):
    _flush(conn)
    kept = outbox.get(run_id)
    if kept:                                          # escalated while the database was down, not stored yet
        r = kept["run"]
        return RunDetail(run_id=run_id, status=r["status"], steps=kept["steps"], plan=r["plan"],
                         priority_breakdown=r["priority_breakdown"])
    if conn is None:
        raise HTTPException(503, "database unavailable")
    run = conn.execute("SELECT run_id, status, plan, priority_breakdown FROM agent_runs WHERE run_id = %s",
                       (run_id,)).fetchone()
    if run is None:
        raise HTTPException(404, f"run {run_id} not found")
    steps = conn.execute("SELECT step_no, tool, args, result, ts FROM agent_steps WHERE run_id = %s ORDER BY step_no",
                         (run_id,)).fetchall()
    return RunDetail(run_id=run["run_id"], status=run["status"], steps=[dict(s) for s in steps],
                     plan=run["plan"], priority_breakdown=run["priority_breakdown"])


def _final_plan(conn, plan: dict, edits: Edits | None) -> tuple[dict, dict]:
    """The plan as approved: the proposal, with the approver's edits checked by code. Returns (final, changes)."""
    final = {k: plan.get(k) for k in ("action", "crew", "customer_message")}
    changes = {}
    for k, v in (edits.model_dump(exclude_none=True) if edits else {}).items():
        if v != final.get(k):
            changes[k] = {"from": final.get(k), "to": v}
            final[k] = v
    if final["action"] in ("link_to_outage", "no_dispatch"):
        final["crew"] = None
    elif "crew" in changes and final["action"] != "dispatch":
        raise HTTPException(422, "a crew can only be set with action dispatch")
    if final["action"] == "dispatch" and changes:
        if not final.get("crew"):
            raise HTTPException(422, "a dispatch needs a crew")
        if not plan.get("feeder_id"):
            raise HTTPException(422, "the run has no feeder: a dispatch cannot be approved")
        crew = conn.execute("SELECT crew_id, zone, skill, status FROM crews WHERE crew_id = %s",
                            (final["crew"],)).fetchone()
        if crew is None:
            raise HTTPException(422, f"crew {final['crew']} does not exist")
        zone = conn.execute("SELECT zone FROM feeders WHERE feeder_id = %s", (plan["feeder_id"],)).fetchone()
        if zone is None or crew["zone"] != zone["zone"]:
            raise HTTPException(422, f"crew {final['crew']} does not work in the feeder's zone")
        if crew["status"] != "available":
            raise HTTPException(422, f"crew {final['crew']} is {crew['status']}, not available")
    return final, changes


@router.post("/runs/{run_id}/approve", response_model=DecisionResult)
def approve(run_id: str, body: Decision, request: Request, user: Approver, conn=Depends(get_conn),
            idempotency_key: Annotated[str | None, Header(max_length=100)] = None):
    """The only path to a side effect. A run is decided once (row lock, then a status check: a second decision gets
    409, or the first answer again when it carries the same Idempotency-Key). Approval opens the drafted ticket and,
    for a dispatch, calls request_dispatch(), which is idempotent per run. Edits are checked before anything is
    written."""
    run = conn.execute("SELECT run_id, status, priority_score, plan FROM agent_runs WHERE run_id = %s FOR UPDATE",
                       (run_id,)).fetchone()
    if run is None:
        raise HTTPException(404, f"run {run_id} not found")
    plan = dict(run.get("plan") or {})
    done = plan.get("approval") or {}
    if run["status"] not in DECIDABLE:
        if idempotency_key and done.get("idempotency_key") == idempotency_key:      # a retried request
            return DecisionResult(run_id=run_id, status=run["status"], priority_score=run["priority_score"],
                                  ticket_id=done.get("ticket_id"), dispatch=done.get("dispatch"))
        raise HTTPException(409, f"run is already {run['status']}")
    if body.edits and body.decision == "reject":
        raise HTTPException(422, "edits apply only to an approval")
    who = body.approved_by or user["username"]
    new = "approved" if body.decision == "approve" else "rejected"
    ticket_id = f"T-{run_id}"
    dispatch = None
    if new == "approved":
        final, changes = _final_plan(conn, plan, body.edits)
        conn.execute("""INSERT INTO tickets (ticket_id, run_id, priority, status, approved_by, feeder_id, crew_id, action)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (ticket_id) DO UPDATE SET status = excluded.status,
                          approved_by = excluded.approved_by, crew_id = excluded.crew_id, action = excluded.action,
                          decided_at = now()""",
                     (ticket_id, run_id, run["priority_score"], "open", who, plan.get("feeder_id"), final.get("crew"),
                      final.get("action")))
        if final.get("action") == "dispatch" and final.get("crew"):
            dispatch = request_dispatch(conn, DispatchArgs(run_id=run_id, ticket_id=ticket_id, crew_id=final["crew"],
                                                           feeder_id=plan.get("feeder_id"), requested_by=who))
    else:
        final, changes = {k: plan.get(k) for k in ("action", "crew", "customer_message")}, {}
        conn.execute("UPDATE tickets SET status = 'cancelled' WHERE ticket_id = %s AND status = 'draft'", (ticket_id,))
    plan["approval"] = {"decision": body.decision, "by": who, "at": datetime.now(timezone.utc).isoformat(),
                        "notes": body.notes, "edits": changes, "final": final,
                        "ticket_id": ticket_id if new == "approved" else None, "dispatch": dispatch,
                        "idempotency_key": idempotency_key}
    conn.execute("UPDATE agent_runs SET status = %s, plan = %s WHERE run_id = %s",
                 (new, json.dumps(plan, default=str), run_id))
    rid = getattr(request.state, "request_id", "")
    conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, %s, %s, %s, %s)",
                 (who, f"run_{new}", run_id, rid, json.dumps({"notes": body.notes, "previous_status": run["status"],
                                                              "edits": changes, "idempotency_key": idempotency_key})))
    if dispatch:
        conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, %s, %s, %s, %s)",
                     (who, "dispatch_requested", run_id, rid, json.dumps(dispatch)))
    return DecisionResult(run_id=run_id, status=new, priority_score=run["priority_score"],
                          ticket_id=ticket_id if new == "approved" else None, dispatch=dispatch)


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
