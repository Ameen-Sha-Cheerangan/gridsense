"""Nightly orchestration (brief Figures 2 and 6).

    1. pipeline        extract -> validate -> quarantine -> load; retried with backoff (it is safe to rerun)
    2. score errors    served forecasts vs the actuals that just arrived  -> forecast_errors
    3. monitor         GET /platform/monitoring?fresh=true: data, error and label drift, staleness -> triggers
    4. per model       no trigger: score with the champion only (nothing registered)
                       trigger:    retrain -> register challenger -> gate through the platform API
                                   (the API records the decision in model_releases and reloads the service)

Run as a long-lived container:  python -m pipeline.scheduler          (sleeps until SCHEDULE_HOUR, IST)
Run once now (demo, CI):         python -m pipeline.scheduler --once
RETRAIN_POLICY=always retrains every night regardless of triggers (useful before the first champion exists).

Each step is independent: a failed load stops everything (never retrain or score on stale data); if one model's
run fails the other still runs; the gate only acts on a model whose retrain finished.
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
RETRAIN_POLICY = os.environ.get("RETRAIN_POLICY", "triggered")      # triggered | always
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
    """Per model: retrain or score only, and why. No monitoring report -> score only (do no harm)."""
    out = {}
    for name in MODELS:
        if policy == "always":
            out[name] = {"retrain": True, "reasons": ["RETRAIN_POLICY=always"]}
        elif mon is None:
            out[name] = {"retrain": False, "reasons": ["monitoring unavailable; scoring with the champion"]}
        else:
            t = mon.get("retrain", {}).get(name, {})
            out[name] = {"retrain": bool(t.get("needed")), "reasons": t.get("reasons", [])}
    return out


def nightly() -> dict:
    settings = get_settings()
    report: dict = {"started": datetime.now(IST).isoformat(), "policy": RETRAIN_POLICY}
    report["pipeline"] = run_pipeline()
    if not report["pipeline"]["ok"]:
        return report                            # never retrain or score on a failed load
    report["error_scoring"] = _module("pipeline.score_errors")

    token, _ = issue_token("scheduler", "admin", settings)
    headers = {"Authorization": f"Bearer {token}"}
    platform = settings.platform_url
    report["models"] = {}
    with httpx.Client(timeout=30) as http:
        try:
            mon = monitoring(http, platform, headers)
            report["stale_feeders"] = mon.get("stale_feeders", [])
        except Exception as e:
            log.error("monitoring failed: %s", e)
            mon = None
        for name, decision in plan(mon).items():
            base, path = MODELS[name]
            entry = {**decision, "run": run_batch(http, base, path, headers, retrain=decision["retrain"])}
            if decision["retrain"] and entry["run"]["ok"]:
                entry["gate"] = gate(http, platform, headers, name)
            report["models"][name] = entry
    report["finished"] = datetime.now(IST).isoformat()
    log.info("nightly: %s", json.dumps(report, default=str))
    return report


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if "--once" in sys.argv:
        print(json.dumps(nightly(), indent=2, default=str))
        return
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
