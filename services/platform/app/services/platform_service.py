"""Business logic for the platform endpoints. No FastAPI imports: callable from tests and jobs."""
import logging
import threading
from datetime import timedelta

import httpx

from app.repositories import platform_repo as repo
from app.services.drift import KS_MAJOR, classify, error_drift, ks, label_drift, psi

log = logging.getLogger("platform")

# Which model each monitored input feeds. Reference = the 90 days before the current 30-day window.
DRIFT_FEATURES = [
    ("forecast", "clean_load", "load_kw", 1.0),
    ("forecast", "weather", "temp_c", 1.0),
    ("forecast", "weather", "humidity_pct", 1.0),
    ("anomaly", "meter_readings", "kwh", 0.1),   # 10% sample keeps the query fast
]
CURRENT_DAYS, REFERENCE_DAYS = 30, 90


def pipeline_status(conn) -> dict:
    runs = repo.latest_runs(conn)
    out = []
    for r in runs:
        rate = (r["rows_quarantined"] / r["rows_in"]) if r["rows_in"] else None
        out.append({**{k: r[k] for k in ("run_id", "status", "started", "finished", "rows_in", "rows_quarantined")},
                    "quarantine_rate": rate})
    last_ok = next((r for r in runs if r["status"] == "success"), None)
    by_reason: dict[str, int] = {}
    if last_ok and last_ok["detail"]:
        for key, n in last_ok["detail"].get("quarantine", {}).items():
            reason = key.split(": ", 1)[-1]
            by_reason[reason] = by_reason.get(reason, 0) + n
    return {"runs": out, "quarantine_by_reason": by_reason, "freshness": repo.freshness(conn)}


_drift_cache: dict = {"at": -1e9, "value": None}
DRIFT_TTL = 300      # a drift report samples hundreds of thousands of rows; recompute at most every 5 minutes


_drift_lock = threading.Lock()


def drift_report(conn, fresh: bool = False) -> dict:
    """Cached; the lock makes concurrent callers (console, scheduler, metrics scrape) share one computation."""
    import time
    asked = time.monotonic()
    with _drift_lock:
        recent = _drift_cache["value"] is not None and (
            _drift_cache["at"] >= asked if fresh else time.monotonic() - _drift_cache["at"] < DRIFT_TTL)
        if recent:
            return _drift_cache["value"]
        value = _drift_report(conn)
        _drift_cache.update(at=time.monotonic(), value=value)
        return value


def _drift_report(conn) -> dict:
    items = []
    for model, table, column, fraction in DRIFT_FEATURES:
        end = repo.max_ts(conn, table)
        if end is None:
            items.append({"model": model, "feature": f"{table}.{column}", "psi": float("nan"), "status": "no_data",
                          "reference_period": "", "current_period": ""})
            continue
        cur_start = end - timedelta(days=CURRENT_DAYS)
        ref_start = cur_start - timedelta(days=REFERENCE_DAYS)
        ref = repo.sample_values(conn, table, column, ref_start, cur_start, fraction)
        cur = repo.sample_values(conn, table, column, cur_start, end + timedelta(hours=1), fraction)
        value = psi(ref, cur)
        d = ks(ref, cur)
        items.append({
            "model": model, "feature": f"{table}.{column}", "psi": round(value, 4) if value == value else -1.0,
            "ks": round(d, 4) if d == d else None,
            "status": classify(value),
            "reference_period": f"{ref_start:%Y-%m-%d} to {cur_start:%Y-%m-%d}",
            "current_period": f"{cur_start:%Y-%m-%d} to {end:%Y-%m-%d}",
        })
    return {"items": items}


from app.core.mlflow_rest import MlflowRest  # noqa: E402
from app.services import model_gate  # noqa: E402


def is_standin(ml: MlflowRest, name: str, version: str) -> bool:
    """A stand-in champion needs no training (seasonal naive, peer-distance rule): its version carries standin=true."""
    tags = ml.version(name, version).get("tags", [])
    return any(t.get("key") == "standin" and t.get("value") == "true" for t in tags)


def model_list(tracking_uri: str | None) -> dict:
    """Registered models with their champion and challenger aliases, read from MLflow's REST API."""
    if not tracking_uri:
        return {"models": [], "source": "unavailable"}
    try:
        r = httpx.get(f"{tracking_uri}/api/2.0/mlflow/registered-models/search",
                      params={"max_results": 100}, timeout=3.0)
        r.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("mlflow unavailable: %s", exc)
        return {"models": [], "source": "unavailable"}
    models = []
    for m in r.json().get("registered_models", []):
        aliases = {a["alias"]: a["version"] for a in m.get("aliases", [])}
        cfg = model_gate.GATES.get(m["name"], model_gate.DEFAULT_GATE)
        value, standin = None, None
        if aliases.get("champion"):
            try:
                ml = MlflowRest(tracking_uri, timeout=3.0)
                value = model_gate._metric(ml, m["name"], aliases["champion"], cfg["metric"])
                standin = is_standin(ml, m["name"], aliases["champion"])
            except Exception as exc:                # the list still renders without the number
                log.warning("metric lookup failed for %s: %s", m["name"], exc)
        models.append({"name": m["name"], "champion": aliases.get("champion"),
                       "challenger": aliases.get("challenger"), "metric": value, "metric_name": cfg["metric"],
                       "champion_standin": standin,
                       "gate": f'{cfg["direction"]} is better, margin {cfg["delta"]:.0%}'})
    return {"models": models, "source": "mlflow"}


# ---- monitoring and retraining triggers (brief Figure 6: "monitoring triggers training") ----
STALE_HOURS = 6            # a feeder whose newest actual is this far behind the newest feeder is stale
MODELS = {"load-forecaster": "forecast", "anomaly-detector": "anomaly"}     # registered model -> drift "model" key


def staleness(conn) -> list[dict]:
    out = []
    for r in repo.feeder_last_ts(conn):
        lag = None if r["last_ts"] is None or r["global_last"] is None else \
            (r["global_last"] - r["last_ts"]).total_seconds() / 3600
        out.append({"feeder_id": r["feeder_id"], "last_actual": r["last_ts"],
                    "hours_behind": round(lag, 1) if lag is not None else None,
                    "stale": lag is None or lag > STALE_HOURS})
    return out


def _served_versions(tracking_uri: str | None) -> tuple[dict[str, str | None], set[str]]:
    """Champion version label per model, and the models whose champion is a stand-in."""
    if not tracking_uri:
        return {}, set()
    try:
        ml = MlflowRest(tracking_uri, timeout=3.0)
        champs = {m: ml.aliases(m).get("champion") for m in MODELS}
        return ({m: (f"{m}-v{v}" if v else None) for m, v in champs.items()},
                {m for m, v in champs.items() if v and is_standin(ml, m, v)})
    except Exception as exc:
        log.warning("mlflow unavailable for monitoring: %s", exc)
        return {}, set()


def monitoring_report(conn, tracking_uri: str | None, fresh: bool = False) -> dict:
    served, standins = _served_versions(tracking_uri)
    errors = []
    for r in repo.error_windows(conn):
        ed = error_drift(r["recent_wape"], r["reference_wape"])
        errors.append({"model_version": r["model_version"], "recent_wape": r["recent_wape"],
                       "reference_wape": r["reference_wape"], "last_day": r["last_day"],
                       "served": r["model_version"] == served.get("load-forecaster"), **ed})
    lw = repo.label_windows(conn)
    labels = {**label_drift((lw["rc"] or 0, lw["rn"] or 0), (lw["fc"] or 0, lw["fn"] or 0)), "last_day": lw["last_day"],
              "recent_inspected": lw["rn"] or 0, "reference_inspected": lw["fn"] or 0}
    stale = staleness(conn)
    drift = drift_report(conn, fresh=fresh)["items"]

    triggers: dict[str, list[str]] = {m: [] for m in MODELS}
    for m, key in MODELS.items():
        if tracking_uri and not served.get(m):
            triggers[m].append("no champion registered")
        if m in standins:
            triggers[m].append("the champion is a stand-in that needs no training; a trained model has not been imported")
        for d in drift:
            if d["model"] == key and (d["status"] == "major" or (d.get("ks") or 0) > KS_MAJOR):
                triggers[m].append(f"input drift on {d['feature']} (PSI {d['psi']}, KS {d.get('ks')})")
    for e in errors:
        if e["served"] and e["status"] == "drift":
            triggers["load-forecaster"].append(f"error drift: recent WAPE {e['ratio']}x the reference")
    if labels["status"] == "drift":
        triggers["anomaly-detector"].append(f"label drift: confirmed rate {labels['reference_rate']} -> {labels['recent_rate']}")
    stale_feeders = [s["feeder_id"] for s in stale if s["stale"]]
    return {"served": served, "standin_champions": sorted(standins), "error_drift": errors[:5], "label_drift": labels, "staleness": stale,
            "stale_feeders": stale_feeders, "data_drift": drift,
            "retrain": {m: {"needed": bool(r), "reasons": r} for m, r in triggers.items()},
            "thresholds": {"stale_hours": STALE_HOURS, "psi_major": 0.25, "ks_major": KS_MAJOR,
                           "error_drift_ratio": 1.25, "label_drift_points": 0.15}}


# ---- service status (Platform Health panel, Operator Home badge) ----
SERVICES = ("platform", "anomaly", "forecast", "knowledge", "agent")


def _probe(name: str, base: str) -> dict:
    import time
    t0 = time.perf_counter()
    try:
        ready = httpx.get(f"{base}/ready", timeout=2.0)
        info = httpx.get(f"{base}/model-info", timeout=2.0)
        body = info.json() if info.status_code == 200 else {}
        return {"service": name, "status": "up" if ready.status_code == 200 else "degraded",
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "version": body.get("version"), "git_sha": body.get("git_sha"),
                "model": body.get("served_model") or body.get("model")}
    except httpx.HTTPError as exc:
        return {"service": name, "status": "down", "latency_ms": None, "version": None, "git_sha": None,
                "model": None, "error": type(exc).__name__}


def service_status(urls: dict[str, str]) -> dict:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(len(urls)) as pool:
        items = list(pool.map(lambda kv: _probe(*kv), urls.items()))
    states = {i["status"] for i in items}
    overall = "healthy" if states == {"up"} else ("down" if "platform" in
               [i["service"] for i in items if i["status"] == "down"] else "degraded")
    return {"overall": overall, "services": items}
