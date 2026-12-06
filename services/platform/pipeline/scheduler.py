"""Nightly orchestration (brief Figures 2 and 6). Models are trained offline and imported; nothing here trains them.

    1. pipeline        extract -> validate -> quarantine -> load; retried with backoff (it is safe to rerun)
    2. score errors    served forecasts vs the actuals that just arrived  -> forecast_errors
    3. monitor         GET /platform/monitoring?fresh=true: data, error and label drift, staleness -> triggers
    4. per model       score with the champion (retrain=false). A model with no champion gets a stand-in that needs
                       no training (forecast: seasonal naive; anomaly: a peer-distance rule), registered by its
                       service with the gate's evidence. A trigger is only reported as "retrain needed" (monitoring,
                       Prometheus alert RetrainNeeded, Platform Health).

First start: when the container starts and no successful pipeline run exists, steps 1-4 run at once, so a fresh
`docker compose up` shows data and models without anyone running the pipeline. When the data is there but a model
has no champion (MLflow volume removed), steps 3 and 4 run at once.

Run as a long-lived container:  python -m pipeline.scheduler          (first start, then sleeps until SCHEDULE_HOUR, IST)
Run once now (demo):             python -m pipeline.scheduler --once
RETRAIN_POLICY: off (default) only reports triggers. triggered and always make the night train through the services'
batch jobs; they exist for a machine that is meant to train and are never set in this stack or in CI.

Each step is independent: a failed load stops everything (never score on stale data); if one model's run fails the
other still runs; the gate only acts on a model whose retrain finished.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.core.config import get_settings
from app.core.security import issue_token

log = logging.getLogger("scheduler")
IST = timezone(timedelta(hours=5, minutes=30))
SCHEDULE_HOUR = int(os.environ.get("SCHEDULE_HOUR", "2"))           # 02:00 IST, after the meter data lands
RETRAIN_POLICY = os.environ.get("RETRAIN_POLICY", "off")            # off | triggered | always
PIPELINE_ATTEMPTS = int(os.environ.get("PIPELINE_ATTEMPTS", "3"))
BACKOFF_S = int(os.environ.get("PIPELINE_BACKOFF_S", "60"))         # 60 s, then 120 s, ...
RUN_TIMEOUT_S = int(os.environ.get("RUN_TIMEOUT_S", "1800"))
POLL_S = 10
MODELS = {   # model name -> (service base URL, batch path)
    "anomaly-detector": (os.environ.get("ANOMALY_URL", "http://anomaly-api:8000"), "/api/v1/anomalies/runs"),
    "load-forecaster": (os.environ.get("FORECAST_URL", "http://forecast-api:8000"), "/api/v1/forecast/runs"),
}


def seconds_until(hour: int, now: datetime | None = None) -> float:
    now = now or datetime.now(IST)
    nxt = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return (nxt - now).total_seconds()


def _module(name: str) -> bool:
    return subprocess.run([sys.executable, "-m", name]).returncode == 0


def run_pipeline(attempts: int = PIPELINE_ATTEMPTS, backoff: int = BACKOFF_S, sleep=time.sleep) -> dict:
    """The pipeline is idempotent, so a transient failure (database restart, file still being copied) is retried."""
    for attempt in range(1, attempts + 1):
        log.info("pipeline: attempt %d/%d", attempt, attempts)
        if _module("pipeline.run"):
            return {"ok": True, "attempts": attempt}
        if attempt < attempts:
            wait = backoff * 2 ** (attempt - 1)
            log.warning("pipeline: failed, retrying in %d s", wait)
            sleep(wait)
    log.error("pipeline: FAILED after %d attempts", attempts)
    return {"ok": False, "attempts": attempts}


def run_batch(http: httpx.Client, base: str, path: str, headers: dict, retrain: bool) -> dict:
    """Start a service's batch (score-only or retrain) and wait for it to finish."""
    r = http.post(base + path, headers=headers, params={"retrain": str(retrain).lower()})
    if r.status_code not in (202, 409):          # 409: already running, wait for that one
        return {"ok": False, "error": f"HTTP {r.status_code} {r.text[:200]}"}
    deadline = time.monotonic() + RUN_TIMEOUT_S
    while time.monotonic() < deadline:
        time.sleep(POLL_S)
        job = http.get(base + path + "/latest", headers=headers).json()
        if job.get("state") == "idle":
            return {"ok": True, "summary": job.get("last")}
        if job.get("state") == "failed":
            return {"ok": False, "error": job.get("error")}
    return {"ok": False, "error": "timed out"}


def monitoring(http: httpx.Client, platform: str, headers: dict) -> dict:
    r = http.get(f"{platform}/api/v1/platform/monitoring", headers=headers, params={"fresh": "true"}, timeout=300)
    r.raise_for_status()
    return r.json()


def gate(http: httpx.Client, platform: str, headers: dict, name: str) -> dict:
    """Through the platform API, not MLflow directly: the release is recorded, audited and the service reloaded."""
    r = http.post(f"{platform}/api/v1/platform/models/{name}/gate", headers=headers, timeout=120)
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code} {r.text[:200]}"}
    body = r.json()
    return {k: body.get(k) for k in ("decision", "reason", "champion", "challenger", "champion_value",
                                     "challenger_value", "release")}


def plan(mon: dict | None, policy: str = RETRAIN_POLICY) -> dict[str, dict]:
    """Per model: retrain or score only, and why. With policy off (the default) a trigger is only reported as
    retrain_needed. No monitoring report -> score only (do no harm). An unknown policy counts as off."""
    out = {}
    for name in MODELS:
        t = (mon or {}).get("retrain", {}).get(name, {})
        needed, reasons = bool(t.get("needed")), list(t.get("reasons", []))
        if policy == "always":
            out[name] = {"retrain": True, "retrain_needed": True, "reasons": ["RETRAIN_POLICY=always"]}
        elif mon is None:
            out[name] = {"retrain": False, "retrain_needed": False,
                         "reasons": ["monitoring unavailable; scoring with the champion"]}
        else:
            out[name] = {"retrain": needed and policy == "triggered", "retrain_needed": needed, "reasons": reasons}
    return out


def score_models(http: httpx.Client, platform: str, headers: dict, mon: dict | None,
                 policy: str = RETRAIN_POLICY) -> dict:
    """Step 4. A score-only run registers a stand-in champion when a model has none; only an opt-in policy trains."""
    out = {}
    for name, decision in plan(mon, policy).items():
        base, path = MODELS[name]
        entry = {**decision, "run": run_batch(http, base, path, headers, retrain=decision["retrain"])}
        if decision["retrain"] and entry["run"]["ok"]:
            entry["gate"] = gate(http, platform, headers, name)
        if decision["retrain_needed"] and not decision["retrain"]:
            log.warning("%s: retrain needed (%s); not trained here: a model trained offline has to be imported",
                        name, "; ".join(decision["reasons"]))
        out[name] = entry
    return out


def nightly(load: bool = True) -> dict:
    """The nightly cycle. load=False skips the pipeline and error scoring (first start with the data already loaded)."""
    settings = get_settings()
    report: dict = {"started": datetime.now(IST).isoformat(), "policy": RETRAIN_POLICY}
    if load:
        report["pipeline"] = run_pipeline()
        if not report["pipeline"]["ok"]:
            return report                        # never retrain or score on a failed load
        report["error_scoring"] = _module("pipeline.score_errors")

    token, _ = issue_token("scheduler", "admin", settings)
    headers = {"Authorization": f"Bearer {token}"}
    platform = settings.platform_url
    with httpx.Client(timeout=30) as http:
        try:
            mon = monitoring(http, platform, headers)
            report["stale_feeders"] = mon.get("stale_feeders", [])
        except Exception as e:
            log.error("monitoring failed: %s", e)
            mon = None
        report["models"] = score_models(http, platform, headers, mon)
    report["finished"] = datetime.now(IST).isoformat()
    log.info("nightly: %s", json.dumps(report, default=str))
    return report


def data_loaded(dsn: str) -> bool:
    import psycopg
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        return conn.execute("SELECT 1 FROM pipeline_runs WHERE status = 'success' LIMIT 1").fetchone() is not None


def models_without_champion(tracking_uri: str | None) -> list[str]:
    if not tracking_uri:
        return []
    from app.core.mlflow_rest import MlflowRest
    ml = MlflowRest(tracking_uri)
    return [name for name in MODELS if not ml.aliases(name).get("champion")]


def first_start() -> dict:
    """On container start: load the data if no load ever succeeded, and give every model a champion and fresh scores.
    Nothing is trained. A check that fails counts as "not done", because every step is safe to repeat."""
    settings = get_settings()
    try:
        loaded = data_loaded(settings.database_url)
    except Exception as e:
        log.warning("first start: could not read pipeline_runs (%s); loading the data", e)
        loaded = False
    if not loaded:
        log.info("first start: no successful pipeline run yet; loading the data now")
        return {"action": "load and score", "report": nightly(load=True)}
    try:
        missing = models_without_champion(settings.mlflow_tracking_uri)
    except Exception as e:
        log.warning("first start: MLflow not readable (%s); scoring anyway", e)
        missing = list(MODELS)
    if missing:
        log.info("first start: data loaded, no champion for %s; scoring now", ", ".join(missing))
        return {"action": "score", "report": nightly(load=False)}
    return {"action": "none: data loaded and every model has a champion"}


def first_start_ok(result: dict) -> bool:
    """For the log line CI waits for: the load (if any) and every model's run succeeded."""
    report = result.get("report", {})
    runs = [m.get("run", {}).get("ok", False) for m in report.get("models", {}).values()]
    return report.get("pipeline", {}).get("ok", True) and all(runs)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if "--once" in sys.argv:
        print(json.dumps(nightly(), indent=2, default=str))
        return
    try:
        result = first_start()
        log.info("first start: done ok=%s %s", first_start_ok(result), json.dumps(result, default=str))
    except Exception:
        log.exception("first start: done ok=False (crashed); the nightly run tries again")
    while True:
        wait = seconds_until(SCHEDULE_HOUR)
        log.info("next run in %.1f h (policy %s)", wait / 3600, RETRAIN_POLICY)
        time.sleep(wait)
        try:
            nightly()
        except Exception:
            log.exception("nightly run crashed; will retry tomorrow")


if __name__ == "__main__":
    main()
