"""Import an offline-trained anomaly model as challenger, after scoring it again here (docs/decisions/0005).

    docker compose cp ./offline/models/<model_id>/. anomaly-api:/tmp/<model_id>
    docker compose exec anomaly-api python -m app.offline.import_model /tmp/<model_id> --by <your login>
(`<folder>/.` copies the folder's contents, so the files land in /tmp/<model_id> whether or not it exists.)

Refuses (registers nothing) when model.joblib does not match its sha256, when it was written with another
scikit-learn than this image's, when it was trained with other pipeline code than this image runs, or when the fixed
holdout here is not the one it was trained with. Otherwise, with the stack's own code and data and fitting nothing:
  1. scores the fixed holdout (HOLDOUT_VERSION) out of fold, from the fold models stored in the artifact;
  2. scores every meter, timed (score_seconds), and runs the sanity checks;
  3. logs a run to MLflow with the gate's evidence (blend_pr_auc, sanity_passed, score_seconds, model_bytes) and the
     lineage tags (git_sha, data_version = the snapshot's, holdout_version, snapshot and model ids, checksums),
     uploads model.joblib and metadata.json, registers a version and gives it the alias **challenger** only;
  4. writes the challenger's ranked list to anomaly_scores (served only once the gate promotes it) and a 'register'
     row to model_releases.
The gate then decides (POST /api/v1/platform/models/anomaly-detector/gate); rollback as usual.
"""
import argparse
import json
import sys
import time
from importlib import metadata
from pathlib import Path

from app.model import pipeline
from app.offline.snapshot import sha256_bytes, sha256_file

MODEL_NAME = "anomaly-detector"
PIPELINE_FILE = Path(pipeline.__file__).resolve()


class ImportRefused(ValueError):
    pass


def verify(folder: Path) -> tuple[dict, bytes]:
    """metadata.json and model.joblib, after the checks that must pass before anything is unpickled."""
    folder = Path(folder)
    if not (folder / "metadata.json").is_file() or not (folder / "model.joblib").is_file():
        raise ImportRefused(f"{folder} must hold metadata.json and model.joblib (the folder train.py wrote)")
    meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
    if meta.get("format") != "gridsense-anomaly-model-1" or meta.get("model") != MODEL_NAME:
        raise ImportRefused(f"not an anomaly model folder (format {meta.get('format')!r})")
    blob = (folder / "model.joblib").read_bytes()
    if sha256_bytes(blob) != meta["artifact"]["sha256"] or len(blob) != meta["artifact"]["bytes"]:
        raise ImportRefused("model.joblib does not match the sha256 in metadata.json (changed or damaged in transfer)")
    trained, here = meta["environment"]["packages"].get("scikit-learn"), metadata.version("scikit-learn")
    if trained != here:
        raise ImportRefused(f"trained with scikit-learn {trained}, this image runs {here}: train again after "
                            f"pip install -r requirements-train.txt from a snapshot of this stack")
    if meta["code"]["pipeline_sha256"] != sha256_file(PIPELINE_FILE):
        raise ImportRefused("trained with other pipeline code than this image runs (pipeline.py sha256 differs): "
                            "export a new snapshot from this stack and train again")
    return meta, blob


def import_model(conn, ml, folder: Path, by: str = "import") -> dict:
    from app.core.mlflow_rest import lineage

    meta, blob = verify(folder)
    model = pipeline.load_model(blob)
    d = pipeline.load(conn)
    try:
        metrics = pipeline.evaluate(model, d)
    except ValueError as e:
        raise ImportRefused(f"{e}: this stack's labels differ from the snapshot the model was trained on") from None
    t0 = time.perf_counter()
    result = pipeline.score(model, d)
    score_seconds = time.perf_counter() - t0
    checks = pipeline.sanity(result, result["n_meters"])
    lin = lineage(conn)
    offline = meta["metrics"].get("blend_pr_auc")
    here = metrics.get("blend_pr_auc")
    reproduced = offline is not None and here is not None and abs(here - offline) < 1e-9
    evidence = {"sanity_passed": int(checks["passed"]), "score_seconds": round(score_seconds, 2),
                "model_bytes": len(blob), "offline_blend_pr_auc": offline, "reproduced": int(reproduced)}
    tags = {"git_sha": lin["git_sha"], "data_version": meta["snapshot"]["data_version"],
            "holdout_version": pipeline.HOLDOUT_VERSION, "gate_metric": "blend_pr_auc",
            "sanity_checks": json.dumps(checks["checks"]), "trained": "true", "trained_offline": "true",
            "imported": "true", "imported_by": by, "snapshot_id": meta["snapshot"]["snapshot_id"],
            "model_id": meta["model_id"], "model_sha256": meta["artifact"]["sha256"],
            "pipeline_sha256": meta["code"]["pipeline_sha256"], "trained_git_sha": meta["code"]["git_sha"],
            "trained_where": meta["trained_where"], "trained_at": meta["trained_at"],
            "scored_on_data_version": lin["data_version"]}
    info = ml.start_run("anomaly", f"imported-{meta['model_id']}", {"imported": "true", "trained_offline": "true"})
    ml.log(info["run_id"],
           params={"features": ",".join(meta["features"]), "window_days": meta["window_days"], **meta["settings"],
                   "seed": meta["seed"], "as_of": meta["as_of"], "fit_seconds": meta["fit_seconds"],
                   "python": meta["environment"]["python"],
                   "packages": json.dumps(meta["environment"]["packages"]),
                   "gate_metric_note": "blend_pr_auc re-scored here on the fixed holdout from the stored fold models "
                                       "(out of fold, nothing fitted); offline_blend_pr_auc is the training run's value"},
           metrics={**{k: v for k, v in metrics.items() if isinstance(v, (int, float))}, **evidence}, tags=tags)
    src = ml.log_artifact_bytes(info, "model/model.joblib", blob)
    ml.log_json_artifact(info, "model/metadata.json", meta)
    ml.end_run(info["run_id"])
    aliases = ml.aliases(MODEL_NAME)
    champion, replaced = aliases.get("champion"), aliases.get("challenger")
    version = ml.register(MODEL_NAME, src, info["run_id"],
                          tags={"trained": "true", "trained_offline": "true", "imported": "true"})
    ml.set_alias(MODEL_NAME, "challenger", version)                 # never champion: only the gate promotes
    scores_run = pipeline.save(conn, result, f"{MODEL_NAME}-v{version}")
    reason = (f"imported {meta['model_id']} as challenger (trained offline on {meta['snapshot']['snapshot_id']}): "
              f"blend_pr_auc {here if here is None else round(here, 4)} re-scored here on the fixed holdout, "
              f"{offline if offline is None else round(offline, 4)} at training")
    detail = {"evidence": evidence, "metrics": metrics, "lineage": tags, "mlflow_run": info["run_id"],
              "scores_run": scores_run, "replaced_challenger": replaced, "sanity": checks}
    conn.execute("INSERT INTO model_releases (model, action, from_version, to_version, decided_by, reason, detail) "
                 "VALUES (%s, 'register', %s, %s, %s, %s, %s)",
                 (MODEL_NAME, champion, version, by, reason, json.dumps(detail, default=str)))
    return {"model": MODEL_NAME, "version": version, "alias": "challenger", "champion": champion,
            "replaced_challenger": replaced, "mlflow_run": info["run_id"], "scores_run": scores_run,
            "blend_pr_auc": here, "offline_blend_pr_auc": offline, "reproduced": reproduced,
            "baseline_pr_auc": metrics.get("baseline_pr_auc"), "sanity_passed": checks["passed"],
            "score_seconds": evidence["score_seconds"], "model_bytes": len(blob),
            "lineage": {k: tags[k] for k in ("git_sha", "data_version", "holdout_version", "snapshot_id")}}


def main(argv: list[str] | None = None) -> dict:
    import psycopg
    from psycopg.rows import dict_row

    from app.core.config import get_settings
    from app.core.mlflow_rest import MlflowRest

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", help="the model folder train.py wrote (metadata.json, model.joblib)")
    ap.add_argument("--by", default="import", help="who imports it (recorded in model_releases and MLflow)")
    args = ap.parse_args(argv)
    s = get_settings()
    if not s.mlflow_tracking_uri:
        raise SystemExit("MLFLOW_TRACKING_URI is not set: run this inside the anomaly-api container")
    try:
        with psycopg.connect(s.database_url, row_factory=dict_row) as conn:
            summary = import_model(conn, MlflowRest(s.mlflow_tracking_uri), Path(args.folder), args.by)
    except ImportRefused as e:
        print(f"import refused, nothing registered: {e}", file=sys.stderr)
        raise SystemExit(2)
    print(json.dumps(summary, indent=2, default=str))
    print("Next: gate it (console: Platform Health -> Models -> Gate, or "
          "POST /api/v1/platform/models/anomaly-detector/gate); roll back with .../rollback")
    return summary


if __name__ == "__main__":
    main()
