"""Batch scoring job: python -m app.batch   (also triggered by POST /api/v1/anomalies/runs or the scheduler).

Trains, evaluates, logs the run to MLflow, registers the model (first = champion, later = challenger),
and writes the ranked list to anomaly_scores. The API serves the newest run.
"""
import json
import logging
import sys
import time

import psycopg
from psycopg.rows import dict_row

from app.core.config import get_settings
from app.core.mlflow_rest import MlflowRest, lineage, register_with_alias
from app.model.pipeline import FEATURES, HOLDOUT_VERSION, WINDOW_DAYS, run, sanity, save

log = logging.getLogger("anomaly.batch")
MODEL_NAME = "anomaly-detector"


def main(retrain: bool = True) -> dict:
    """retrain=False: refresh the scores with the same code and settings as the champion and label them with the
    champion's version; nothing is registered, so no gate decision is needed. Isolation Forest is refitted on the
    current population by design, so a score-only run still follows today's meters."""
    s = get_settings()
    with psycopg.connect(s.database_url, row_factory=dict_row) as conn:
        t0 = time.perf_counter()
        result = run(conn)
        score_seconds = time.perf_counter() - t0
        m = result["metrics"]
        checks = sanity(result, result["n_meters"])
        artifact = {"features": FEATURES, "coefficients": m.get("coefficients"), "as_of": result["as_of"]}
        evidence = {"sanity_passed": int(checks["passed"]), "score_seconds": round(score_seconds, 2),
                    "model_bytes": len(json.dumps(artifact))}
        tags = {**lineage(conn), "holdout_version": HOLDOUT_VERSION, "gate_metric": "blend_pr_auc",
                "sanity_checks": json.dumps(checks["checks"])}
        version, alias, mlflow_run = None, None, None
        if not retrain:
            champ = MlflowRest(s.mlflow_tracking_uri).aliases(MODEL_NAME).get("champion") if s.mlflow_tracking_uri else None
            if not champ:
                raise RuntimeError("no champion to score with; run with retrain=true first")
            run_id = save(conn, result, f"{MODEL_NAME}-v{champ}")
            summary = {"mode": "score_only", "run_id": run_id, "model_version": f"{MODEL_NAME}-v{champ}",
                       "meters": result["n_meters"], "sanity": checks}
            log.info("anomaly scoring done %s", json.dumps(summary))
            return summary
        if s.mlflow_tracking_uri:
            try:
                ml = MlflowRest(s.mlflow_tracking_uri)
                info = ml.start_run("anomaly", f"blend-{result['as_of']}", {"squad": "anomaly", "as_of": result["as_of"]})
                mlflow_run = info["run_id"]
                ml.log(mlflow_run,
                       params={"features": ",".join(FEATURES), "window_days": WINDOW_DAYS,
                               "unsupervised": "IsolationForest(300) per category",
                               "supervised": "LogisticRegression(balanced, C=0.5)", "blend": "0.5 rank + 0.5 rank",
                               "evaluation": "out-of-fold, features as of inspection date"},
                       metrics={**{k: v for k, v in m.items() if isinstance(v, (int, float))}, **evidence},
                       tags=tags)
                src = ml.log_json_artifact(info, "model/model.json", artifact)
                ml.end_run(mlflow_run)
                version, alias = register_with_alias(ml, MODEL_NAME, info, src)
            except Exception as e:                       # tracking is not allowed to stop scoring
                log.warning("mlflow logging failed: %s", e)
        model_version = f"{MODEL_NAME}-v{version}" if version else "anomaly-blend-unregistered"
        run_id = save(conn, result, model_version)
    summary = {"run_id": run_id, "model_version": model_version, "alias": alias, "mlflow_run": mlflow_run,
               "as_of": result["as_of"], "meters": result["n_meters"],
               "metrics": {k: v for k, v in m.items() if k != "coefficients"}, "release_evidence": {**evidence, **tags}}
    log.info("anomaly batch done %s", json.dumps(summary))
    return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(main(), indent=2, default=str))
    sys.exit(0)
