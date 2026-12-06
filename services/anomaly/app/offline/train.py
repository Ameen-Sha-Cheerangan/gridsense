"""Train the anomaly blend offline from a snapshot alone (Google Colab or a laptop): docs/decisions/0005.

    cd <snapshot>/code && python -B -m app.offline.train --snapshot .. --out <folder>
    (in the repository: cd services/anomaly && python -B -m app.offline.train --snapshot <snapshot> --out <folder>)

Reads the snapshot written by app/offline/export.py (checksums checked), fits with app.model.pipeline.fit() (the same
code the stack runs, copied into the snapshot and checked against its manifest), evaluates on the fixed holdout, and
writes <out>/<model_id>/model.joblib and metadata.json. Needs no database, MLflow, token or repository clone.
Seeds are fixed (--seed, default 7): the same snapshot and package versions give the same model and numbers.
"""
import argparse
import json
import platform
import random
import sys
import time
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

import numpy as np

from app.model import pipeline
from app.offline.snapshot import read_tables, sha256_bytes, sha256_file

APP_ROOT = Path(__file__).resolve().parents[1]


class TrainError(RuntimeError):
    pass


def check_environment(manifest: dict, allow_mismatch: bool = False) -> dict:
    """The packages here against the stack's (manifest). scikit-learn must match exactly: the stack unpickles the
    model with its own version. The others are recorded; a difference is reported."""
    wanted = manifest["environment"]["packages"]
    have = {p: metadata.version(p) for p in wanted}
    diff = {p: {"stack": wanted[p], "here": have[p]} for p in wanted if have[p] != wanted[p]}
    if "scikit-learn" in diff and not allow_mismatch:
        raise TrainError(f"scikit-learn {have['scikit-learn']} here, the stack runs {wanted['scikit-learn']}: "
                         f"pip install -r requirements-train.txt from the snapshot folder, then run again")
    return {"python": platform.python_version(), "packages": have, "differs_from_stack": diff}


def check_code(manifest: dict) -> dict:
    """The pipeline code running here must be the code exported with the snapshot (same sha256)."""
    rel = "app/model/pipeline.py"
    here = sha256_file(APP_ROOT.parent / rel)
    if here != manifest["code"][rel]:
        raise TrainError(f"{rel} here differs from the one exported with the snapshot: run from <snapshot>/code, "
                         f"or export a new snapshot from the stack that runs this code")
    return {"pipeline_sha256": here, "git_sha": manifest["git_sha"]}


def train(snapshot: Path, out: Path, seed: int = 7, allow_mismatch: bool = False) -> dict:
    tables, manifest = read_tables(snapshot)
    env = check_environment(manifest, allow_mismatch)
    code = check_code(manifest)
    random.seed(seed)
    np.random.seed(seed)                        # pipeline passes random_state=seed everywhere; this is a backstop

    d = pipeline.build(tables)
    t0 = time.perf_counter()
    model = pipeline.fit(d, seed)
    fit_seconds = time.perf_counter() - t0
    metrics = pipeline.evaluate(model, d)
    t0 = time.perf_counter()
    result = pipeline.score(model, d)
    score_seconds = time.perf_counter() - t0
    checks = pipeline.sanity(result, result["n_meters"])
    blob = pipeline.dump_model(model)

    trained_at = datetime.now(timezone.utc)
    model_id = f"anomaly-model-{manifest['content_id']}-s{seed}-{trained_at:%Y%m%dT%H%M%S}"
    folder = Path(out) / model_id
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "model.joblib").write_bytes(blob)
    meta = {
        "format": "gridsense-anomaly-model-1", "model_id": model_id, "model": "anomaly-detector",
        "kind": model["kind"], "settings": model["settings"], "seed": seed, "features": model["features"],
        "window_days": model["window_days"], "as_of": model["as_of"],
        "artifact": {"file": "model.joblib", "bytes": len(blob), "sha256": sha256_bytes(blob)},
        "snapshot": {"snapshot_id": manifest["snapshot_id"], "content_id": manifest["content_id"],
                     "data_version": manifest["data_version"], "exported_at": manifest["created_at"],
                     "rows": {n: t["rows"] for n, t in manifest["tables"].items()}},
        "code": code, "holdout_version": model["holdout_version"],
        "environment": env, "trained_where": "colab" if Path("/content").is_dir() else "local",
        "trained_at": trained_at.isoformat(timespec="seconds"), "fit_seconds": round(fit_seconds, 1),
        "metrics": {k: v for k, v in metrics.items()}, "coefficients": model["coefficients"],
        "sanity": checks, "score_seconds": round(score_seconds, 2), "n_meters": result["n_meters"],
    }
    (folder / "metadata.json").write_text(json.dumps(meta, indent=2, default=str), encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> dict:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--snapshot", required=True, help="the snapshot folder (holds manifest.json)")
    ap.add_argument("--out", required=True, help="folder to write the model folder into")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--allow-version-mismatch", action="store_true",
                    help="train even if scikit-learn differs from the stack's (the import will refuse the model)")
    args = ap.parse_args(argv)
    try:
        meta = train(Path(args.snapshot), Path(args.out), args.seed, args.allow_version_mismatch)
    except Exception as e:                                       # one readable line in Colab, not a traceback
        print(f"training failed: {e}", file=sys.stderr)
        raise SystemExit(1)
    m = meta["metrics"]
    print(json.dumps({"model_folder": str(Path(args.out) / meta["model_id"]), "snapshot": meta["snapshot"]["snapshot_id"],
                      "blend_pr_auc": m.get("blend_pr_auc"), "baseline_pr_auc": m.get("baseline_pr_auc"),
                      "blend_precision_at_10": m.get("blend_precision_at_10"), "sanity_passed": meta["sanity"]["passed"],
                      "model_bytes": meta["artifact"]["bytes"], "fit_seconds": meta["fit_seconds"]}, indent=2))
    print("Download the model folder above (model.joblib + metadata.json) and import it: docs/runbook.md")
    return meta


if __name__ == "__main__":
    main()
