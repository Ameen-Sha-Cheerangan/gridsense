from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.core.config import Settings, get_settings
from app.core.observability import render_metrics

router = APIRouter(tags=["health"])


@router.get("/health")
def health():
    return {"status": "alive"}


def _index_state(request: Request) -> str:
    """ok once the shipped and the uploaded documents are both indexed; otherwise building, loading_uploads or
    failed (the library's error is in the log)."""
    lib = getattr(request.app.state, "library", None)
    if lib is None or lib.state == "building":
        return "building"
    if lib.state == "failed":
        return "failed"
    return "ok" if lib.complete else "loading_uploads"


@router.get("/ready")
def ready(request: Request):
    index = _index_state(request)
    try:
        with request.app.state.pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
        database = "ok"
    except Exception:
        database = "unavailable"
    body = {"status": "ready" if database == index == "ok" else "not_ready", "database": database, "index": index}
    return body if body["status"] == "ready" else JSONResponse(status_code=503, content=body)


@router.get("/model-info")
def model_info(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    lib = getattr(request.app.state, "library", None)
    index = lib.index if lib else None
    generator = getattr(request.app.state, "generator", None)
    return {"service": settings.service_name, "version": settings.service_version,
            "model_version": settings.model_version, "git_sha": settings.git_sha,
            "index": {"version": index.version if index else None, "state": _index_state(request),
                      "documents": len(index.docs) if index else 0, "passages": len(index.passages) if index else 0,
                      "chunk_words": lib.cap if lib else None, "overlap_words": lib.overlap if lib else None},
            "llm": generator.info() if generator else None}


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(settings: Annotated[Settings, Depends(get_settings)]):
    return render_metrics(settings.service_name, settings.service_version)
