"""Forecast batch: python -m app.batch   (also POST /api/v1/forecast/runs or the scheduler).

1. Rolling-origin backtest of the ridge model against both baselines (brief Figures 2 and 9).
2. Error scoring: per feeder-day WAPE/RMSE into forecast_errors (the learning loop's input).
3. Fit on all data, log to MLflow with the model as a JSON artifact, register (first = champion,
   later = challenger, which waits for the platform's model gate).
4. Forecast batch: next 24 hours for every feeder into forecasts, from the CHAMPION model.

retrain=False (what the scheduler runs; it never trains): forecast with the champion only. When the registry has no
champion, the stand-in that needs no training (app/model/standin.py, seasonal naive) is evaluated on the fixed
holdout, logged with the gate's evidence, registered as champion and used. Trained models are imported, not trained here.
"""
import json
import logging

import numpy as np
import psycopg
from psycopg.rows import dict_row

from app.core.config import get_settings
from app.core.mlflow_rest import MlflowRest, lineage, register_with_alias
from app.model.data import load_frame
from app.model import standin
from app.model.ridge import fit, future_rows, predict, rolling_origin, sanity

log = logging.getLogger("forecast.batch")
MODEL_NAME = "load-forecaster"
BASELINE_VERSION = "seasonal-naive-7d"
ALPHA = 1.0
# Fixed, versioned holdout for the model gate: 4 weekly origins x 7 days ending at this hour (UTC; 23:00 IST).
HOLDOUT_END = "2024-09-30T17:30:00Z"
HOLDOUT_VERSION = "load-holdout-v1: 4 x 7 days ending 2024-09-30 23:00 IST"


def load_champion(ml: MlflowRest) -> tuple[dict | None, str | None]:
    version = ml.aliases(MODEL_NAME).get("champion")
    if not version:
        return None, None
    mv = ml.version(MODEL_NAME, version)
    run = ml.get_run(mv["run_id"])
    return ml.read_json_artifact(run["info"]["artifact_uri"], "model/model.json"), f"{MODEL_NAME}-v{version}"


def main(retrain: bool = True) -> dict:
    s = get_settings()
    with psycopg.connect(s.database_url, row_factory=dict_row) as conn:
        df = load_frame(conn)
        if not retrain:
            return _score_only(conn, df, s)
        bt = rolling_origin(df, alpha=ALPHA, last=HOLDOUT_END)
        model = fit(df, alpha=ALPHA)
        checks = sanity(df, model, len(model["feeders"]))
        evidence = {"sanity_passed": int(checks["passed"]), "predict_ms": round(checks["predict_ms"], 2),
                    "model_bytes": len(json.dumps(model))}
        tags = {**lineage(conn), "holdout_version": HOLDOUT_VERSION, "gate_metric": "wape", "gate_direction": "lower",
                "sanity_checks": json.dumps(checks["checks"])}
        version, alias, ml = None, None, None
        if s.mlflow_tracking_uri:
            try:
                ml = MlflowRest(s.mlflow_tracking_uri)
                info = ml.start_run("forecast", f"ridge-{model['train_end'][:10]}", {"squad": "forecast"})
                ml.log(info["run_id"],
                       params={"model": "ridge", "alpha": ALPHA, "lags": model["lags"], "feeders": len(model["feeders"]),
                               "evaluation": "rolling origin, 4 weekly origins x 7 days, refit each origin",
                               "weather": "temperature at t-24 (no future actuals)"},
                       metrics={**bt["metrics"], "wape": bt["metrics"]["ridge_wape"], **evidence},
                       tags=tags)
                src = ml.log_json_artifact(info, "model/model.json", model)
                ml.end_run(info["run_id"])
                version, alias = register_with_alias(ml, MODEL_NAME, info, src)
            except Exception as e:
                log.warning("mlflow logging failed: %s", e)
                ml = None
        trained_version = f"{MODEL_NAME}-v{version}" if version else "ridge-unregistered"

        # Error scoring for the learning loop.
        rows = [(e["feeder_id"], e["day"], e["wape"], e["rmse"],
                 trained_version if e["model"] == "ridge" else BASELINE_VERSION) for e in bt["errors"]]
        _write_errors(conn, rows)

        # Forecast batch with the champion (which may be an older version than the one just trained).
        serve_model, serve_version = (load_champion(ml) if ml else (None, None))
        if serve_model is None:
            serve_model, serve_version = model, trained_version
        future = future_rows(df).copy()
        future["p"] = predict(future, serve_model)
        future = future.dropna(subset=["p"])
        with conn.cursor() as cur:
            cur.executemany("""INSERT INTO forecasts (feeder_id, target_ts, predicted_kw, model_version)
                               VALUES (%s, %s, %s, %s)
                               ON CONFLICT (feeder_id, target_ts, model_version)
                               DO UPDATE SET predicted_kw = EXCLUDED.predicted_kw, created_at = now()""",
                            [(r.feeder_id, r.ts.to_pydatetime(), float(r.p), serve_version)
                             for r in future.itertuples()])
    summary = {"trained_version": trained_version, "alias": alias, "served_version": serve_version,
               "metrics": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in bt["metrics"].items()},
               "forecast_rows": int(len(future)), "error_rows": len(rows), "release_evidence": {**evidence, **tags},
               "mean_prediction_kw": float(np.nanmean(future["p"])) if len(future) else None}
    log.info("forecast batch done %s", json.dumps(summary, default=str))
    return summary


def _write_forecasts(conn, df, model: dict, version: str) -> int:
    future = future_rows(df).copy()
    future["p"] = predict(future, model)
    future = future.dropna(subset=["p"])
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO forecasts (feeder_id, target_ts, predicted_kw, model_version)
                           VALUES (%s, %s, %s, %s)
                           ON CONFLICT (feeder_id, target_ts, model_version)
                           DO UPDATE SET predicted_kw = EXCLUDED.predicted_kw, created_at = now()""",
                        [(r.feeder_id, r.ts.to_pydatetime(), float(r.p), version) for r in future.itertuples()])
    return int(len(future))


def _write_errors(conn, rows: list[tuple]) -> None:
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO forecast_errors (feeder_id, day, wape, rmse, model_version)
                           VALUES (%s, %s, %s, %s, %s)
                           ON CONFLICT (feeder_id, day, model_version)
                           DO UPDATE SET wape = EXCLUDED.wape, rmse = EXCLUDED.rmse""", rows)


def register_standin(conn, df, ml: MlflowRest | None) -> tuple[dict, str, dict]:
    """Register the seasonal-naive stand-in as champion with the evidence the gate reads. Nothing is fitted.
    Without MLflow it is served unregistered under the baseline's name."""
    model = standin.build(df)
    bt = standin.backtest(df, last=HOLDOUT_END)
    checks = sanity(df, model, len(model["feeders"]))
    evidence = {"sanity_passed": int(checks["passed"]), "predict_ms": round(checks["predict_ms"], 2),
                "model_bytes": len(json.dumps(model))}
    tags = {**lineage(conn), "holdout_version": HOLDOUT_VERSION, "gate_metric": "wape", "gate_direction": "lower",
            "sanity_checks": json.dumps(checks["checks"]), "standin": "true", "trained": "false"}
    version = BASELINE_VERSION
    if ml is not None:
        info = ml.start_run("forecast", f"standin-{standin.KIND}", {"standin": "true", "trained": "false"})
        ml.log(info["run_id"],
               params={"model": standin.KIND, "training": "none: predicts the load of the same hour one week earlier",
                       "evaluation": "same window as the rolling-origin holdout, nothing fitted",
                       "feeders": len(model["feeders"])},
               metrics={**bt["metrics"], **evidence}, tags=tags)
        src = ml.log_json_artifact(info, "model/model.json", model)
        ml.end_run(info["run_id"])
        if ml.aliases(MODEL_NAME).get("champion"):        # another run registered one meanwhile: use that
            model, version = load_champion(ml)
            return model, version, {"standin_registered": False}
        v = ml.register(MODEL_NAME, src, info["run_id"], tags={"standin": "true", "trained": "false"})
        ml.set_alias(MODEL_NAME, "champion", v)
        version = f"{MODEL_NAME}-v{v}"
    # The stand-in's holdout errors, under its own version and as the baseline: its skill over the baseline is 0.
    _write_errors(conn, [(e["feeder_id"], e["day"], e["wape"], e["rmse"], v_)
                         for e in bt["errors"] for v_ in {version, BASELINE_VERSION}])
    log.info("stand-in champion %s registered (holdout WAPE %.4f)", version, bt["metrics"]["wape"] or float("nan"))
    return model, version, {"standin_registered": ml is not None, "metrics": bt["metrics"],
                            "release_evidence": {**evidence, **tags}}


def _score_only(conn, df, s) -> dict:
    """Nightly forecast with the current champion; nothing is trained (Flow A step 4). With no champion yet the
    stand-in is registered first, so a fresh stack serves forecasts without any training."""
    ml = MlflowRest(s.mlflow_tracking_uri) if s.mlflow_tracking_uri else None
    model, version = load_champion(ml) if ml else (None, None)     # MLflow down: raise, do not replace the champion
    extra = {}
    if model is None:
        model, version, extra = register_standin(conn, df, ml)
    n = _write_forecasts(conn, df, model, version)
    summary = {"mode": "score_only", "served_version": version, "forecast_rows": n, **extra}
    log.info("forecast scoring done %s", json.dumps(summary, default=str))
    return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(main(), indent=2, default=str))
