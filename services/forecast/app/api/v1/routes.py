"""Forecast API (contracts/api/forecast.yaml).

Serves the CHAMPION model from the MLflow registry. On a fresh stack that is the stand-in that needs no training
(seasonal naive, app/model/standin.py); a model trained offline replaces it by being registered and passing the
platform's model gate. If MLflow or the model is unavailable it falls back to the seasonal-naive baseline and says
so in model_version.
"""
import logging
import math
import time
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.db import get_conn
from app.core.security import require_role

router = APIRouter(tags=["forecast"])
Cfg = Annotated[Settings, Depends(get_settings)]
WEEK = timedelta(days=7)
BASELINE = "seasonal-naive-7d"
log = logging.getLogger("forecast.api")
Reader = Annotated[dict, Depends(require_role("operator", "planner"))]


class Point(BaseModel):
    target_ts: datetime
    predicted_kw: float


class Forecast(BaseModel):
    feeder_id: str
    model_version: str
    points: list[Point]
    last_actual: datetime | None = None
    data_stale: bool = False       # brief 8.1 staleness rule: this feeder's data is behind the others


STALE_HOURS = 6


class SummaryItem(BaseModel):
    feeder_id: str
    peak_kw: float
    peak_ts: datetime
    energy_kwh: float


class ForecastSummary(BaseModel):
    items: list[SummaryItem]
    model_version: str


class Accuracy(BaseModel):
    feeder_id: str
    window: str
    wape: float | None
    rmse: float | None
    baselines: dict
    model_version: str


def predict(history: dict[datetime, float], last_ts: datetime, horizon: int) -> list[tuple[datetime, float]]:
    """Seasonal naive: same hour last week. Hours with no history are skipped, never invented."""
    out = []
    for h in range(1, horizon + 1):
        t = last_ts + timedelta(hours=h)
        src = t - WEEK
        while src > last_ts:            # horizons beyond a week reuse the latest week again
            src -= WEEK
        if src in history:
            out.append((t, history[src]))
    return out


def wape(actual: list[float], pred: list[float]) -> float | None:
    denom = sum(abs(a) for a in actual)
    return None if not actual or denom == 0 else sum(abs(a - p) for a, p in zip(actual, pred)) / denom


def rmse(actual: list[float], pred: list[float]) -> float | None:
    return None if not actual else math.sqrt(sum((a - p) ** 2 for a, p in zip(actual, pred)) / len(actual))


def _history(conn, feeder_id: str):
    rows = conn.execute("""
        SELECT ts_start, load_kw FROM clean_load
        WHERE feeder_id = %s AND load_kw IS NOT NULL
          AND ts_start > (SELECT max(ts_start) FROM clean_load WHERE feeder_id = %s) - interval '14 days'
        ORDER BY ts_start""", (feeder_id, feeder_id)).fetchall()
    if not rows:
        raise HTTPException(404, f"no load data for feeder {feeder_id}")
    return {r["ts_start"]: r["load_kw"] for r in rows}, rows[-1]["ts_start"]


_job: dict = {"state": "idle", "last": None, "error": None}


def _run_batch(retrain: bool = True):
    from app.batch import main
    _job.update(state="running", error=None, retrain=retrain)
    try:
        _job["last"] = main(retrain=retrain)
        _job["state"] = "idle"
        _champ["at"] = 0.0                              # reload the champion on the next request
    except Exception as e:
        _job.update(state="failed", error=str(e)[:300])


@router.post("/forecast/runs", status_code=202)
def start_run(background: BackgroundTasks, user: Annotated[dict, Depends(require_role("admin"))],
              retrain: bool = True):
    """Backtest, score errors, train, register, and write the next 24 hours for every feeder.
    retrain=false (what the scheduler runs): forecast with the current champion and train nothing; with no
    champion yet, the stand-in that needs no training is registered as champion first."""
    if _job["state"] == "running":
        raise HTTPException(409, "a forecast run is already running")
    background.add_task(_run_batch, retrain)
    return {"status": "started"}


@router.get("/forecast/runs/latest")
def latest_run(user: Reader):
    return _job


_champ: dict = {"at": 0.0, "model": None, "version": None}
CHAMPION_TTL = 300        # re-read the registry every 5 minutes, so a promotion or rollback takes effect


def champion(settings: Settings) -> tuple[dict | None, str | None]:
    if settings.mlflow_tracking_uri and time.monotonic() - _champ["at"] > CHAMPION_TTL:
        _champ["at"] = time.monotonic()
        try:
            from app.batch import load_champion
            from app.core.mlflow_rest import MlflowRest
            _champ["model"], _champ["version"] = load_champion(MlflowRest(settings.mlflow_tracking_uri, timeout=3))
        except Exception as e:
            log.warning("champion not loaded, using baseline: %s", e)
            _champ["model"], _champ["version"] = None, None
    return _champ["model"], _champ["version"]


def _naive_points(conn, feeder_id: str, horizon: int) -> list[tuple[datetime, float]]:
    hist, last = _history(conn, feeder_id)
    return predict(hist, last, horizon)


@router.get("/forecast/summary", response_model=ForecastSummary)
def summary(user: Reader, settings: Cfg, conn=Depends(get_conn)):
    """Next 24 hours for every feeder (peak and energy), from the newest forecast batch."""
    rows = conn.execute("""
        WITH v AS (SELECT model_version FROM forecasts ORDER BY created_at DESC LIMIT 1),
             last AS (SELECT feeder_id, max(ts_start) AS m FROM clean_load GROUP BY feeder_id)
        SELECT f.feeder_id, f.target_ts, f.predicted_kw, f.model_version
        FROM forecasts f JOIN v USING (model_version) JOIN last l ON l.feeder_id = f.feeder_id
        WHERE f.target_ts > l.m AND f.target_ts <= l.m + interval '24 hours'
        ORDER BY f.feeder_id, f.target_ts""").fetchall()
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["feeder_id"], []).append((r["target_ts"], r["predicted_kw"]))
    version = rows[0]["model_version"] if rows else BASELINE
    if not rows:                                       # no batch yet: compute the baseline live
        for f in [r["feeder_id"] for r in conn.execute("SELECT feeder_id FROM feeders ORDER BY 1").fetchall()]:
            try:
                by[f] = _naive_points(conn, f, 24)
            except HTTPException:
                continue
    items = []
    for f, pts in sorted(by.items()):
        if pts:
            peak_ts, peak = max(pts, key=lambda p: p[1])
            items.append(SummaryItem(feeder_id=f, peak_kw=round(peak, 2), peak_ts=peak_ts,
                                     energy_kwh=round(sum(p[1] for p in pts), 1)))
    return ForecastSummary(items=items, model_version=version)


@router.get("/forecast/{feeder_id}", response_model=Forecast)
def forecast(feeder_id: str, user: Reader, settings: Cfg, conn=Depends(get_conn),
             horizon: int = Query(24, ge=1, le=168)):
    feeder_id = feeder_id.strip().upper()
    model, version = champion(settings)
    pts: list[tuple[datetime, float]] = []
    if model is not None and feeder_id in model["feeders"]:
        from app.model.data import load_frame
        from app.model.ridge import predict as ridge_predict
        df = load_frame(conn, feeder_id, days=16)
        last = df.dropna(subset=["y"])["ts"].max()
        fut = df[df["ts"] > last].head(horizon).copy()
        fut["p"] = ridge_predict(fut, model)
        pts = [(r.ts.to_pydatetime(), float(r.p)) for r in fut.itertuples() if not math.isnan(r.p)]
    if len(pts) < horizon:                             # beyond 24 h, or no champion: baseline for the rest
        naive = _naive_points(conn, feeder_id, horizon)
        have = {t for t, _ in pts}
        extra = [(t, kw) for t, kw in naive if t not in have]
        if not pts:
            version = BASELINE
        elif extra:
            version = f"{version}+{BASELINE} beyond 24h"
        pts += extra
    for t, kw in pts:       # provenance: what was served, idempotently
        conn.execute("""INSERT INTO forecasts (feeder_id, target_ts, predicted_kw, model_version)
                        VALUES (%s, %s, %s, %s) ON CONFLICT (feeder_id, target_ts, model_version)
                        DO UPDATE SET predicted_kw = EXCLUDED.predicted_kw""", (feeder_id, t, kw, version))
    fresh = conn.execute("""SELECT (SELECT max(ts_start) FROM clean_load WHERE feeder_id = %s AND NOT is_estimated) AS mine,
                                   (SELECT max(ts_start) FROM clean_load) AS newest""", (feeder_id,)).fetchone() or {}
    mine, newest = fresh.get("mine"), fresh.get("newest")
    stale = bool(newest) and (mine is None or (newest - mine).total_seconds() > STALE_HOURS * 3600)
    return Forecast(feeder_id=feeder_id, model_version=version, last_actual=mine, data_stale=stale,
                    points=[Point(target_ts=t, predicted_kw=round(kw, 2)) for t, kw in pts])


@router.post("/model/reload")
def reload_model(user: Annotated[dict, Depends(require_role("admin"))], settings: Cfg):
    """Release path (brief 8.1): re-read the champion alias now instead of waiting for the cache to expire."""
    _champ["at"] = -1e9
    _, version = champion(settings)
    return {"served_version": version or BASELINE}


@router.get("/forecast/{feeder_id}/accuracy", response_model=Accuracy)
def accuracy(feeder_id: str, user: Reader, settings: Cfg, conn=Depends(get_conn),
             window: str = Query("7d", pattern=r"^\d{1,3}d$")):
    """Errors over the last N scored days for the champion against the seasonal-naive baseline
    (from forecast_errors, written by the batch). Before any batch: a live backtest of the baselines."""
    feeder_id = feeder_id.strip().upper()
    days = int(window[:-1])
    _, version = champion(settings)
    rows = conn.execute("""
        SELECT model_version, avg(wape) AS wape, avg(rmse) AS rmse, count(*) AS days
        FROM forecast_errors WHERE feeder_id = %s
          AND day > (SELECT max(day) FROM forecast_errors WHERE feeder_id = %s) - %s
        GROUP BY model_version""", (feeder_id, feeder_id, days)).fetchall()
    scored = {r["model_version"]: r for r in rows}
    model_row = scored.get(version) if version else None
    if model_row is None:
        model_row = next((r for v, r in scored.items() if v != BASELINE), None)
    if model_row and BASELINE in scored:
        b = scored[BASELINE]
        return Accuracy(feeder_id=feeder_id, window=window, wape=round(model_row["wape"], 4),
                        rmse=round(model_row["rmse"], 2),
                        baselines={BASELINE: {"wape": round(b["wape"], 4), "rmse": round(b["rmse"], 2)},
                                   "skill_vs_seasonal_naive": round(1 - model_row["wape"] / b["wape"], 4),
                                   "days_scored": model_row["days"]},
                        model_version=model_row["model_version"])
    rows = conn.execute("""
        SELECT a.load_kw AS actual, w.load_kw AS week_ago, d.load_kw AS day_ago
        FROM clean_load a
        JOIN clean_load w ON w.feeder_id = a.feeder_id AND w.ts_start = a.ts_start - interval '7 days'
        JOIN clean_load d ON d.feeder_id = a.feeder_id AND d.ts_start = a.ts_start - interval '1 day'
        WHERE a.feeder_id = %s
          AND a.ts_start > (SELECT max(ts_start) FROM clean_load WHERE feeder_id = %s) - make_interval(days => %s)
          AND a.load_kw IS NOT NULL AND w.load_kw IS NOT NULL AND d.load_kw IS NOT NULL""",
        (feeder_id, feeder_id, days)).fetchall()
    if not rows:
        raise HTTPException(404, f"no load data for feeder {feeder_id}")
    actual = [r["actual"] for r in rows]
    week = [r["week_ago"] for r in rows]
    day = [r["day_ago"] for r in rows]
    w_model, w_day = wape(actual, week), wape(actual, day)
    return Accuracy(feeder_id=feeder_id, window=window, wape=round(w_model, 4), rmse=round(rmse(actual, week), 2),
                    baselines={"same_hour_yesterday": {"wape": round(w_day, 4), "rmse": round(rmse(actual, day), 2)},
                               "skill_vs_yesterday": round(1 - w_model / w_day, 4) if w_day else None,
                               "hours_compared": len(rows)},
                    model_version=BASELINE)
