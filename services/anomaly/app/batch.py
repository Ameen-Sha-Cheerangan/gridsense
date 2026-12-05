"""Batch scoring job: python -m app.batch   (also triggered by POST /api/v1/anomalies/runs or the scheduler).

Trains, evaluates, logs the run to MLflow, registers the model (first = champion, later = challenger),
and writes the ranked list to anomaly_scores. The API serves the newest run.

retrain=False (what the scheduler runs; it never trains): score with the champion. When the registry has no
champion, the stand-in that needs no training (pipeline.run_standin, a peer-distance rule) is evaluated on the fixed
holdout, logged with the gate's evidence, registered as champion and used. Trained models are imported, not trained here.
"""
import json
import logging
import sys
import time

import psycopg
from psycopg.rows import dict_row

from app.core.config import get_settings
from app.core.mlflow_rest import MlflowRest, lineage, register_with_alias
from app.model.pipeline import (FEATURES, HOLDOUT_VERSION, STANDIN_FEATURES, STANDIN_KIND, WINDOW_DAYS, run,
                                run_standin, sanity, save)

log = logging.getLogger("anomaly.batch")
MODEL_NAME = "anomaly-detector"


def is_standin(ml: MlflowRest, version: str) -> bool:
    tags = ml.version(MODEL_NAME, version).get("tags", [])
    return any(t.get("key") == "standin" and t.get("value") == "true" for t in tags)


def register_standin(conn, ml: MlflowRest | None) -> tuple[dict, str, dict]:
    """Score with the peer-distance rule and, with MLflow, register it as champion with the evidence the gate reads.
    Nothing is fitted. Returns the result, the version label and the evidence."""
    t0 = time.perf_counter()
    result = run_standin(conn)
    score_seconds = time.perf_counter() - t0
    checks = sanity(result, result["n_meters"])
    artifact = {"kind": STANDIN_KIND, "features": STANDIN_FEATURES, "trained": False,
                "score": "percentile rank of max(0, -peer_z) + 4 x zero_share, peers = same category"}
    pr_auc = result["metrics"].get("standin_pr_auc")
    evidence = {"sanity_passed": int(checks["passed"]), "score_seconds": round(score_seconds, 2),
                "model_bytes": len(json.dumps(artifact))}
    tags = {**lineage(conn), "holdout_version": HOLDOUT_VERSION, "gate_metric": "blend_pr_auc",
            "sanity_checks": json.dumps(checks["checks"]), "standin": "true", "trained": "false"}
    version = STANDIN_KIND.replace("_", "-")
    if ml is not None:
        info = ml.start_run("anomaly", f"standin-{STANDIN_KIND}", {"standin": "true", "trained": "false"})
        ml.log(info["run_id"],
               params={"model": STANDIN_KIND, "training": "none: a fixed rule on peer distance and zero readings",
                       "features": ",".join(STANDIN_FEATURES), "window_days": WINDOW_DAYS,
                       "evaluation": "fixed holdout labels, features as of each inspection date",
                       "gate_metric_note": "blend_pr_auc holds this rule's PR-AUC on the fixed holdout, under the "
                                           "gate's metric name, so a trained model is compared with it"},
               metrics={**result["metrics"], "blend_pr_auc": pr_auc, **evidence}, tags=tags)
        src = ml.log_json_artifact(info, "model/model.json", artifact)
        ml.end_run(info["run_id"])
        champ = ml.aliases(MODEL_NAME).get("champion")
        if champ:                                            # another run registered one meanwhile: label with it
            return result, f"{MODEL_NAME}-v{champ}", {"standin_registered": False}
        v = ml.register(MODEL_NAME, src, info["run_id"], tags={"standin": "true", "trained": "false"})
        ml.set_alias(MODEL_NAME, "champion", v)
        version = f"{MODEL_NAME}-v{v}"
    log.info("stand-in champion %s registered (holdout PR-AUC %s)", version, pr_auc)
    return result, version, {"standin_registered": ml is not None, "metrics": result["metrics"],
                             "release_evidence": {**evidence, **tags}}


def main(retrain: bool = True) -> dict:
    """retrain=False: refresh the scores with the champion and label them with its version; nothing is trained.
    With no champion, or a stand-in champion, the peer-distance rule scores (registered first if there is no
    champion). A trained blend champion is re-scored with its own code and settings, which refits Isolation Forest
    on today's meters by design."""
    s = get_settings()
    with psycopg.connect(s.database_url, row_factory=dict_row) as conn:
        if not retrain:
            ml = MlflowRest(s.mlflow_tracking_uri) if s.mlflow_tracking_uri else None
            champ = ml.aliases(MODEL_NAME).get("champion") if ml else None   # MLflow down: raise, change nothing
            if champ is None or is_standin(ml, champ):
                if champ is None:
                    result, model_version, extra = register_standin(conn, ml)
                else:
                    result, model_version, extra = run_standin(conn), f"{MODEL_NAME}-v{champ}", {}
                checks = sanity(result, result["n_meters"])
                run_id = save(conn, result, model_version)
                summary = {"mode": "score_only", "run_id": run_id, "model_version": model_version,
                           "model": STANDIN_KIND, "meters": result["n_meters"], "sanity": checks, **extra}
                log.info("anomaly scoring done %s", json.dumps(summary, default=str))
                return summary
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
        if not retrain:                                  # a trained champion: re-score with its code and settings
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
