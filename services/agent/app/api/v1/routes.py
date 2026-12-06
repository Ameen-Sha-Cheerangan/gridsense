"""Operations Agent API (contracts/api/agent.yaml). Thin HTTP layer: the logic is in app/services/triage.py, every SQL
statement in app/repositories/runs.py.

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
from collections.abc import Iterator
from contextlib import suppress
from datetime import datetime, timezone
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings, get_settings
from app.core.db import get_conn, get_conn_or_none
from app.core.ratelimit import limited
from app.core.security import require_role
from app.repositories import runs as repo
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


def _commit(conn) -> None:
    if hasattr(conn, "commit"):
        conn.commit()


def _flush(conn) -> None:
    """Store runs kept while the database was down, now that it answers."""
    if conn is not None and outbox.pending():
        with suppress(psycopg.Error):
            outbox.flush(conn, repo.store_run)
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
            repo.store_run(conn, item)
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
    return RunList(items=[Run(**r) for r in repo.list_runs(conn, status)])


def _detail(run_id: str, conn) -> RunDetail:
    """One run with its steps: a run kept while the database was down, else the stored one (404 if neither)."""
    _flush(conn)
    kept = outbox.get(run_id)
    if kept:                                          # escalated while the database was down, not stored yet
        r = kept["run"]
        return RunDetail(run_id=run_id, status=r["status"], steps=kept["steps"], plan=r["plan"],
                         priority_breakdown=r["priority_breakdown"])
    if conn is None:
        raise HTTPException(503, "database unavailable")
    run = repo.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, f"run {run_id} not found")
    steps = repo.get_steps(conn, run_id)
    return RunDetail(run_id=run["run_id"], status=run["status"], steps=[dict(s) for s in steps],
                     plan=run["plan"], priority_breakdown=run["priority_breakdown"])


@router.get("/runs/{run_id}", response_model=RunDetail)
def run_detail(run_id: str, user: Operator, conn=Depends(get_conn_or_none)):
    return _detail(run_id, conn)


def _event(name: str, data) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


@router.get("/runs/{run_id}/stream")
def run_stream(run_id: str, user: Operator, conn=Depends(get_conn_or_none)):
    """The run's trace as server-sent events: one `step` event per stored step, in order, then `done` with the status,
    plan and priority breakdown. Read before streaming starts, so an unknown run is a 404 envelope, not a stream.
    Triage stores a run's steps together when the run ends, so the stream sends what is stored."""
    body = _detail(run_id, conn).model_dump(mode="json")      # the same JSON as GET /runs/{run_id}

    def events() -> Iterator[str]:
        for step in body["steps"]:
            yield _event("step", step)
        yield _event("done", {k: body[k] for k in ("run_id", "status", "plan", "priority_breakdown")})

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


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
        crew = repo.get_crew(conn, final["crew"])
        if crew is None:
            raise HTTPException(422, f"crew {final['crew']} does not exist")
        zone = repo.feeder_zone(conn, plan["feeder_id"])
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
    run = repo.lock_run(conn, run_id)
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
        repo.open_ticket(conn, ticket_id, run_id, run["priority_score"], who, plan.get("feeder_id"), final.get("crew"),
                         final.get("action"))
        if final.get("action") == "dispatch" and final.get("crew"):
            dispatch = request_dispatch(conn, DispatchArgs(run_id=run_id, ticket_id=ticket_id, crew_id=final["crew"],
                                                           feeder_id=plan.get("feeder_id"), requested_by=who))
    else:
        final, changes = {k: plan.get(k) for k in ("action", "crew", "customer_message")}, {}
        repo.cancel_draft_ticket(conn, ticket_id)
    plan["approval"] = {"decision": body.decision, "by": who, "at": datetime.now(timezone.utc).isoformat(),
                        "notes": body.notes, "edits": changes, "final": final,
                        "ticket_id": ticket_id if new == "approved" else None, "dispatch": dispatch,
                        "idempotency_key": idempotency_key}
    repo.save_decision(conn, run_id, new, plan)
    rid = getattr(request.state, "request_id", "")
    repo.audit(conn, who, f"run_{new}", run_id, rid, {"notes": body.notes, "previous_status": run["status"],
                                                     "edits": changes, "idempotency_key": idempotency_key})
    if dispatch:
        repo.audit(conn, who, "dispatch_requested", run_id, rid, dispatch)
    return DecisionResult(run_id=run_id, status=new, priority_score=run["priority_score"],
                          ticket_id=ticket_id if new == "approved" else None, dispatch=dispatch)


@router.post("/briefing", response_model=Briefing)
def briefing(request: Request, user: Operator, settings: Cfg, conn=Depends(get_conn)):
    counts = repo.briefing_counts(conn)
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
