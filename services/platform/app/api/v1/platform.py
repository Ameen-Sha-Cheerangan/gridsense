from typing import Annotated

import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from app.core.config import Settings, get_settings
from app.core.db import get_conn
from app.core.security import current_user, issue_token, require_role
from app.repositories import platform_repo as repo
from app.schemas.platform import DriftReport, ModelList, PipelineStatus, ReleaseList, ServiceStatus
from app.services import platform_service as svc

router = APIRouter(prefix="/platform", tags=["platform"])
Admin = Annotated[dict, Depends(require_role("admin"))]


@router.get("/pipeline-status", response_model=PipelineStatus)
def pipeline_status(_: Admin, conn=Depends(get_conn)):
    return svc.pipeline_status(conn)


@router.get("/drift", response_model=DriftReport)
def drift(_: Admin, conn=Depends(get_conn)):
    return svc.drift_report(conn)


@router.get("/monitoring")
def monitoring(_: Admin, settings: Annotated[Settings, Depends(get_settings)], conn=Depends(get_conn),
               fresh: bool = False):
    """Error drift, label drift, data drift (PSI + KS), per-feeder staleness and the retraining triggers they imply.
    fresh=true recomputes drift instead of using the 5-minute cache (the scheduler asks for this after a load)."""
    return svc.monitoring_report(conn, settings.mlflow_tracking_uri, fresh=fresh)


@router.get("/services", response_model=ServiceStatus)
def services(_: Annotated[dict, Depends(current_user)], settings: Annotated[Settings, Depends(get_settings)]):
    """Readiness and version of every service. Any signed-in user: it drives the health badge on Operator Home."""
    return svc.service_status(settings.service_urls())


@router.get("/releases", response_model=ReleaseList)
def releases(_: Admin, conn=Depends(get_conn), limit: int = 20):
    """Model release history: every gate decision and rollback."""
    return {"items": repo.releases(conn, min(max(limit, 1), 100))}


@router.get("/models", response_model=ModelList)
def models(_: Admin, settings: Annotated[Settings, Depends(get_settings)]):
    return svc.model_list(settings.mlflow_tracking_uri)


def _ml(settings: Settings):
    from app.core.mlflow_rest import MlflowRest
    if not settings.mlflow_tracking_uri:
        raise HTTPException(503, "MLflow is not configured")
    return MlflowRest(settings.mlflow_tracking_uri, timeout=5)


OWNER = {"load-forecaster": "forecast", "anomaly-detector": "anomaly"}     # which service serves which model


def _reload_and_verify(settings: Settings, model: str) -> dict:
    """Release path step 4-5 (brief 8.1): tell the serving service to reload the champion, then verify health."""
    import httpx
    svc_name = OWNER.get(model)
    if not svc_name:
        return {"reloaded": False, "reason": "no service serves this model"}
    base = settings.service_urls()[svc_name]
    token, _ = issue_token("platform-release", "admin", settings)
    try:
        r = httpx.post(f"{base}/api/v1/model/reload", headers={"Authorization": f"Bearer {token}"}, timeout=30)
        ready = httpx.get(f"{base}/ready", timeout=5)
        return {"reloaded": r.status_code == 200, "service": svc_name, "served": r.json() if r.status_code == 200 else None,
                "healthy": ready.status_code == 200}
    except httpx.HTTPError as e:
        return {"reloaded": False, "service": svc_name, "healthy": False, "error": type(e).__name__}


def _audit(conn, user: dict, action: str, obj: str, request: Request, detail: dict):
    conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, %s, %s, %s, %s)",
                 (user["username"], action, obj, getattr(request.state, "request_id", ""), json.dumps(detail, default=str)))


@router.post("/models/{name}/gate")
def gate_model(name: str, request: Request, user: Admin, settings: Annotated[Settings, Depends(get_settings)],
               conn=Depends(get_conn), apply: bool = True, accept_new_holdout: bool = False):
    """Compare challenger with champion on the model's gate metric; promote or reject (Figure 6).
    accept_new_holdout=true settles a 'needs_reevaluation': promote on the absolute checks alone (admin decision)."""
    from app.services.model_gate import gate
    try:
        result = gate(_ml(settings), name, apply=apply, accept_new_holdout=accept_new_holdout)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(503, f"MLflow error: {str(e)[:200]}")
    if result.get("applied") and result["decision"] in ("promote", "reject", "needs_reevaluation"):
        repo.record_release(conn, name, result["decision"], result.get("champion"), result.get("challenger"),
                            user["username"], result.get("reason", ""),
                            {"checks": result.get("checks"), "accept_new_holdout": accept_new_holdout})
        if result["decision"] == "promote":
            result["release"] = _reload_and_verify(settings, name)
    _audit(conn, user, "model_gate", name, request, result)
    return result


@router.post("/models/{name}/rollback")
def rollback_model(name: str, request: Request, user: Admin, settings: Annotated[Settings, Depends(get_settings)],
                   conn=Depends(get_conn)):
    """One-step rollback: champion alias back to the previous champion."""
    from app.services.model_gate import rollback
    try:
        result = rollback(_ml(settings), name)
    except Exception as e:
        raise HTTPException(503, f"MLflow error: {str(e)[:200]}")
    if result.get("rolled_back"):
        repo.record_release(conn, name, "rollback", result["from_version"], result["to_version"], user["username"],
                            "manual rollback", {})
        result["release"] = _reload_and_verify(settings, name)
    _audit(conn, user, "model_rollback", name, request, result)
    return result


# ---- raw zone: CSV uploads into blob storage (brief Figure 2, step 1) ----

def _store():
    from pipeline import raw_store
    try:
        return raw_store.open_store()
    except Exception as e:
        raise HTTPException(503, f"raw storage unavailable: {type(e).__name__}")


@router.get("/raw-files")
def raw_files(_: Admin):
    """The raw CSVs the next pipeline run will read (blob container gridsense-raw, folder current/)."""
    from app.services import raw_files as rf
    try:
        return rf.listing(_store())
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(503, f"raw storage unavailable: {type(e).__name__}")


@router.post("/raw-files", status_code=201)
async def upload_raw_file(request: Request, user: Admin, conn=Depends(get_conn),
                          file: UploadFile = File(...), name: str | None = Form(None)):
    """Upload one raw CSV (or .csv.gz). Checked first: known file, readable, has rows, keeps every column of the
    file it replaces. The replaced version is kept under history/. The next pipeline run picks it up."""
    from app.services import raw_files as rf
    target = (name or file.filename or "").strip().lstrip("/")
    data = await file.read(rf.MAX_BYTES + 1)
    store = _store()
    try:
        result = rf.upload(store, target, data)
    except rf.RejectedUpload as e:
        _audit(conn, user, "raw_upload_rejected", target, request, {"reason": str(e), "bytes": len(data)})
        raise HTTPException(422, str(e))
    except Exception as e:
        raise HTTPException(503, f"raw storage unavailable: {type(e).__name__}")
    _audit(conn, user, "raw_upload", target, request, {k: result[k] for k in ("size", "md5", "replaces", "storage")})
    return result

