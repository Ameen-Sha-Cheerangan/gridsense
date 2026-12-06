from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.core.config import Settings, get_settings
from app.core.observability import render_metrics
from app.services.planner import PLAN_PROMPT_VERSION, LLMPlanner
from app.services.triage import EXTRACT_PROMPT_VERSION, EXTRACTOR_VERSION, PLANNER_VERSION, LLMExtractor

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
def model_info(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    """What triage uses now: the language model's extractor, planner and prompts when a key is configured, the rules
    otherwise. "llm" shows the provider, model and any cooldown, never the key."""
    llm = getattr(request.app.state, "llm", None)
    on = bool(llm and llm.configured)
    return {"service": settings.service_name, "version": settings.service_version,
            "model_version": settings.model_version, "git_sha": settings.git_sha,
            "extractor_version": LLMExtractor.version if on else EXTRACTOR_VERSION,
            "planner_version": LLMPlanner.version if on else PLANNER_VERSION,
            "prompt_version": {"extract": EXTRACT_PROMPT_VERSION, "plan": PLAN_PROMPT_VERSION} if on else None,
            "llm": llm.status() if llm else None}


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(settings: Annotated[Settings, Depends(get_settings)]):
    return render_metrics(settings.service_name, settings.service_version)
