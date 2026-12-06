"""Anomaly MVP (contracts/api/anomaly.yaml).

Baseline model "peer-zscore": each meter's last 30 days are compared with meters of the same category.
Low consumption against peers, many zero hours and a flat night/day profile raise the score.
Replace score_meters() with the real detector (e.g. Isolation Forest per category); keep the response shape.
"""
import math
import statistics
import time
import uuid
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.db import get_conn
from app.core.security import require_role

router = APIRouter(tags=["anomalies"])
Operator = Annotated[dict, Depends(require_role("operator"))]
Cfg = Annotated[Settings, Depends(get_settings)]

# Per-meter features over the last 30 days of data. Hours are in IST because stored times are UTC.
FEATURES_SQL = """
WITH last AS (SELECT max(ts_start) AS m FROM meter_readings)
SELECT r.meter_id, m.category, m.feeder_id,
       avg(r.kwh) * 24                                             AS daily_kwh,
       avg((r.kwh = 0)::int)::float8                               AS zero_share,
       avg(r.kwh) FILTER (WHERE extract(hour FROM r.ts_start AT TIME ZONE 'Asia/Kolkata') BETWEEN 0 AND 5)
         / NULLIF(avg(r.kwh) FILTER (WHERE extract(hour FROM r.ts_start AT TIME ZONE 'Asia/Kolkata') BETWEEN 10 AND 17), 0)
                                                                   AS night_day_ratio
FROM meter_readings r JOIN meters m USING (meter_id), last
WHERE r.ts_start > last.m - interval '30 days' AND r.kwh IS NOT NULL
GROUP BY r.meter_id, m.category, m.feeder_id
"""


def robust_z(value: float, peers: list[float]) -> float:
    """(value - median) / (1.4826 * MAD). Robust to the outliers we are looking for."""
    med = statistics.median(peers)
    mad = statistics.median(abs(p - med) for p in peers) * 1.4826
    return 0.0 if mad == 0 else (value - med) / mad


def score_meters(rows: list[dict]) -> list[dict]:
    by_cat: dict[str, list[float]] = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r["daily_kwh"])
    ratios: dict[str, list[float]] = {}
    for r in rows:
        if r["night_day_ratio"] is not None:
            ratios.setdefault(r["category"], []).append(r["night_day_ratio"])
    out = []
    for r in rows:
        z = robust_z(r["daily_kwh"], by_cat[r["category"]])
        rz = robust_z(r["night_day_ratio"], ratios[r["category"]]) if r["night_day_ratio"] is not None else 0.0
        score = max(0.0, -z) + 4 * r["zero_share"] + max(0.0, rz) * 0.5
        reasons = []
        if z < -2:
            reasons.append(f"uses {abs(z):.1f} robust SDs less than other {r['category']} meters")
        if r["zero_share"] > 0.2:
            reasons.append(f"{r['zero_share']:.0%} of hours read zero")
        if rz > 2:
            reasons.append("night use unusually high compared with day use")
        out.append({**r, "score": round(score, 4), "z": round(z, 3), "reasons": reasons})
    out.sort(key=lambda x: x["score"], reverse=True)
    for i, r in enumerate(out, 1):
        r["rank"] = i
    return out


class Anomaly(BaseModel):
    meter_id: str
    score: float
    rank: int
    reasons: list[str]
    model_version: str
    run_id: str
    scored_at: datetime


class AnomalyList(BaseModel):
    items: list[Anomaly]
    model_version: str


class AnomalyDetail(BaseModel):
    meter_id: str
    feeder_id: str
    category: str
    history_kwh: list[float]
    peer_band_kwh: list[float]
    features: dict


class FeedbackIn(BaseModel):
    outcome: Literal["confirmed", "false_positive", "no_issue", "access_denied"]
    inspector: str | None = None
    notes: str | None = None


class Feedback(BaseModel):
    inspection_id: str
    status: str


_cache: dict = {"at": 0.0, "rows": None}
CACHE_SECONDS = 600      # scores change only when the pipeline reloads data


def _scored(conn) -> list[dict]:
    if _cache["rows"] is None or time.monotonic() - _cache["at"] > CACHE_SECONDS:
        _cache["rows"] = score_meters(conn.execute(FEATURES_SQL).fetchall())
        _cache["at"] = time.monotonic()
    return _cache["rows"]


_champ: dict = {"at": -1e9, "version": None}


def served_version(settings: Settings) -> str | None:
    """Model version behind the 'champion' alias, so a rollback changes what is served (cached 5 minutes)."""
    if not settings.mlflow_tracking_uri:
        return None
    if time.monotonic() - _champ["at"] > 300:
        try:
            from app.core.mlflow_rest import MlflowRest
            v = MlflowRest(settings.mlflow_tracking_uri, timeout=3.0).aliases("anomaly-detector").get("champion")
            _champ["version"] = f"anomaly-detector-v{v}" if v else None
        except Exception:
            pass                                   # MLflow down: keep the last known champion
        _champ["at"] = time.monotonic()
    return _champ["version"]


@router.post("/model/reload")
def reload_model(user: Annotated[dict, Depends(require_role("admin"))], settings: Cfg):
    """Release path (brief 8.1): re-read the champion alias and drop cached lists now."""
    _champ["at"] = -1e9
    _cache.update(at=0.0, rows=None)
    return {"served_version": served_version(settings)}


LATEST_RUN_SQL = """
SELECT s.meter_id, s.score, s.rank, s.reasons, s.model_version, s.run_id, s.scored_at, m.feeder_id
FROM anomaly_scores s JOIN meters m USING (meter_id)
WHERE s.run_id = (SELECT run_id FROM anomaly_scores                 -- the champion's newest run, else the newest
                  ORDER BY (model_version = %s) DESC NULLS LAST, scored_at DESC LIMIT 1)
  AND (%s::text IS NULL OR m.feeder_id = %s)
ORDER BY s.rank LIMIT %s"""


@router.get("/anomalies", response_model=AnomalyList)
def list_anomalies(user: Operator, settings: Cfg, conn=Depends(get_conn),
                   feeder_id: str | None = None, top_k: int = Query(20, ge=1, le=600), since: date | None = None):
    """Serves the newest batch run (blend model). Before the first batch run, falls back to the live baseline."""
    feeder_id = feeder_id.strip().upper() if feeder_id else None
    rows = conn.execute(LATEST_RUN_SQL, (served_version(settings), feeder_id, feeder_id, top_k)).fetchall()
    if rows:
        items = [Anomaly(meter_id=r["meter_id"], score=r["score"], rank=i, reasons=r["reasons"] or [],
                         model_version=r["model_version"], run_id=r["run_id"], scored_at=r["scored_at"])
                 for i, r in enumerate(rows, 1)]
        return AnomalyList(items=items, model_version=rows[0]["model_version"])
    scored = _scored(conn)
    if feeder_id:
        scored = [r for r in scored if r["feeder_id"] == feeder_id]
    now = datetime.now(timezone.utc)
    run_id = f"{settings.model_version}-{now:%Y%m%d}"
    items = [Anomaly(meter_id=r["meter_id"], score=r["score"], rank=i, reasons=r["reasons"],
                     model_version=settings.model_version, run_id=run_id, scored_at=now)
             for i, r in enumerate(scored[:top_k], 1)]
    return AnomalyList(items=items, model_version=settings.model_version)


@router.get("/anomalies/{meter_id}", response_model=AnomalyDetail)
def meter_detail(meter_id: str, user: Operator, conn=Depends(get_conn)):
    meter_id = meter_id.strip().upper()
    meter = conn.execute("SELECT meter_id, feeder_id, category FROM meters WHERE meter_id = %s",
                         (meter_id,)).fetchone()
    if meter is None:
        raise HTTPException(404, f"meter {meter_id} not found")
    # Daily kWh for the meter and the median of its category peers on the same feeder (last 30 days, IST days).
    rows = conn.execute("""
        WITH last AS (SELECT max(ts_start) AS m FROM meter_readings),
        daily AS (
          SELECT r.meter_id, (r.ts_start AT TIME ZONE 'Asia/Kolkata')::date AS day, sum(r.kwh) AS kwh
          FROM meter_readings r JOIN meters m USING (meter_id), last
          WHERE m.feeder_id = %s AND m.category = %s AND r.ts_start > last.m - interval '30 days'
          GROUP BY 1, 2)
        SELECT day,
               max(kwh) FILTER (WHERE meter_id = %s)                    AS own,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY kwh)         AS peer_median
        FROM daily GROUP BY day ORDER BY day""",
        (meter["feeder_id"], meter["category"], meter_id)).fetchall()
    own = [r["own"] for r in rows if r["own"] is not None]
    peers = [r["peer_median"] for r in rows]
    features = {"days": len(rows), "mean_daily_kwh": round(statistics.fmean(own), 3) if own else None,
                "peer_mean_daily_kwh": round(statistics.fmean(peers), 3) if peers else None}
    return AnomalyDetail(meter_id=meter_id, feeder_id=meter["feeder_id"], category=meter["category"],
                         history_kwh=[round(x, 3) if x is not None and not math.isnan(x) else 0.0 for x in
                                      (r["own"] for r in rows)],
                         peer_band_kwh=[round(x, 3) for x in peers], features=features)


@router.post("/anomalies/{meter_id}/feedback", response_model=Feedback, status_code=201)
def feedback(meter_id: str, body: FeedbackIn, user: Operator, conn=Depends(get_conn)):
    meter_id = meter_id.strip().upper()
    if conn.execute("SELECT 1 FROM meters WHERE meter_id = %s", (meter_id,)).fetchone() is None:
        raise HTTPException(404, f"meter {meter_id} not found")
    inspection_id = f"INS-{uuid.uuid4().hex[:10].upper()}"
    conn.execute("INSERT INTO inspection_labels (inspection_id, meter_id, inspected_on, outcome, inspector) "
                 "VALUES (%s, %s, %s, %s, %s)",
                 (inspection_id, meter_id, date.today(), body.outcome, body.inspector or user["username"]))
    return Feedback(inspection_id=inspection_id, status="recorded")


_job: dict = {"state": "idle", "last": None, "error": None}


def _run_batch(retrain: bool = True):
    from app.batch import main            # heavy imports only when a run is requested
    _job.update(state="running", error=None, retrain=retrain)
    try:
        _job["last"] = main(retrain=retrain)
        _job["state"] = "idle"
    except Exception as e:                 # reported by GET /anomalies/runs/latest
        _job.update(state="failed", error=str(e)[:300])


@router.post("/anomalies/runs", status_code=202)
def start_run(background: BackgroundTasks, user: Annotated[dict, Depends(require_role("admin"))],
              retrain: bool = True):
    """Start a batch scoring run (train, evaluate, log to MLflow, write anomaly_scores).
    retrain=false (what the scheduler runs): score with the current champion and train nothing; with no
    champion yet, the stand-in that needs no training (a peer-distance rule) is registered as champion first."""
    if _job["state"] == "running":
        raise HTTPException(409, "a scoring run is already running")
    background.add_task(_run_batch, retrain)
    return {"status": "started"}


@router.get("/anomalies/runs/latest")
def latest_run(user: Operator):
    return _job
