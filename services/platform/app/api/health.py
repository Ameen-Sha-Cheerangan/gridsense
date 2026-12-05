from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.core.config import Settings, get_settings
from app.core.observability import render_metrics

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
    return {"service": settings.service_name, "version": settings.service_version, "git_sha": settings.git_sha,
            "model": None, "note": "The platform service serves no model; it reports on everyone else's."}


_gauges: dict = {"at": 0.0, "text": ""}
GAUGE_TTL = 300          # drift needs a few queries; recompute at most every 5 minutes


def platform_gauges(request: Request) -> str:
    """Business gauges for alerting: pipeline freshness and outcome, quarantine rate, drift PSI, feeder staleness,
    error drift of the served forecaster, label-rate change and the retraining triggers."""
    import math
    import time
    from datetime import datetime, timezone

    from app.services import platform_service as svc

    if time.monotonic() - _gauges["at"] < GAUGE_TTL:
        return _gauges["text"]
    lines = []
    try:
        with request.app.state.pool.connection(timeout=2) as conn:
            st = svc.pipeline_status(conn)
            ok = [r for r in st["runs"] if r["status"] == "success"]
            if ok:
                age = (datetime.now(timezone.utc) - ok[0]["finished"]).total_seconds() / 3600
                lines += ["# TYPE gridsense_pipeline_last_success_age_hours gauge",
                          f"gridsense_pipeline_last_success_age_hours {age:.3f}",
                          "# TYPE gridsense_quarantine_rate gauge",
                          f"gridsense_quarantine_rate {ok[0]['quarantine_rate'] or 0:.6f}"]
            if st["runs"]:
                lines += ["# TYPE gridsense_pipeline_last_run_failed gauge",
                          f"gridsense_pipeline_last_run_failed {int(st['runs'][0]['status'] == 'failed')}"]
            lines.append("# TYPE gridsense_drift_psi gauge")
            for it in svc.drift_report(conn)["items"]:
                if not math.isnan(it["psi"]):
                    lines.append(f'gridsense_drift_psi{{model="{it["model"]}",feature="{it["feature"]}"}} {it["psi"]:.4f}')
            from app.core.config import get_settings
            mon = svc.monitoring_report(conn, get_settings().mlflow_tracking_uri)
            lines += ["# TYPE gridsense_stale_feeders gauge", f"gridsense_stale_feeders {len(mon['stale_feeders'])}"]
            served = [e for e in mon["error_drift"] if e["served"] and e["ratio"] is not None]
            if served:
                lines += ["# TYPE gridsense_error_drift_ratio gauge",
                          f'gridsense_error_drift_ratio{{model_version="{served[0]["model_version"]}"}} {served[0]["ratio"]:.4f}']
            ld = mon["label_drift"]
            if ld.get("change") is not None:
                lines += ["# TYPE gridsense_label_rate_change gauge", f"gridsense_label_rate_change {ld['change']:.4f}"]
            lines.append("# TYPE gridsense_retrain_needed gauge")
            for m, r in mon["retrain"].items():
                lines.append(f'gridsense_retrain_needed{{model="{m}"}} {int(r["needed"])}')
    except Exception as e:                     # metrics must never fail the scrape
        lines.append(f"# gauges unavailable: {type(e).__name__}")
    _gauges.update(at=time.monotonic(), text="\n".join(lines) + "\n")
    return _gauges["text"]


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    return render_metrics(settings.service_name, settings.service_version) + platform_gauges(request)
