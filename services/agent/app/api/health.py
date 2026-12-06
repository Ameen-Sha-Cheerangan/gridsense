from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.core.config import Settings, get_settings
from app.core.observability import render_metrics
from app.services.triage import EXTRACTOR_VERSION, PLANNER_VERSION

router = APIRouter(tags=["health"])


@router.get("/health")
def health():
    return {"status": "alive"}


@router.get("/ready")
def ready(request: Request):
    try:
        with request.app.state.pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
        return {"status": "ready", "database": "ok"}
    except Exception:
        return JSONResponse(status_code=503, content={"status": "not_ready", "database": "unavailable"})


@router.get("/model-info")
def model_info(settings: Annotated[Settings, Depends(get_settings)]):
    return {"service": settings.service_name, "version": settings.service_version,
            "model_version": settings.model_version, "git_sha": settings.git_sha,
            "extractor_version": EXTRACTOR_VERSION, "planner_version": PLANNER_VERSION, "prompt_version": None}


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(settings: Annotated[Settings, Depends(get_settings)]):
    return render_metrics(settings.service_name, settings.service_version)
