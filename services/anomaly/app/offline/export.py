"""Export a versioned snapshot of the anomaly model's training data, to train it offline (docs/decisions/0005).

    docker compose exec anomaly-api python -m app.offline.export --out /tmp/offline
    docker compose cp anomaly-api:/tmp/offline/<snapshot_id>/. ./offline/<snapshot_id>
(`<folder>/.` copies the folder's contents, so the copy lands in the same place whether or not the target exists;
the repository's offline/ folder, ignored by git, must exist.)

Writes <out>/<snapshot_id>/ (layout in app/offline/snapshot.py): the query results the model is built from
(app.model.pipeline.SOURCES) as Parquet, a manifest with data_version, row counts and sha256 checksums, the stack's
own pipeline and training code, and the package versions to train with. snapshot_id = anomaly-<data_version>-<content
hash>, so a new pipeline load or a new inspection label gives a new snapshot, and the same data gives the same id.
Reads only; trains nothing.
"""
import argparse
import json
import platform
import shutil
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]           # the `app` package
CODE_FILES = ["app/__init__.py", "app/model/__init__.py", "app/model/pipeline.py",
              "app/offline/__init__.py", "app/offline/snapshot.py", "app/offline/train.py"]
PACKAGES = ["numpy", "pandas", "scipy", "scikit-learn", "joblib", "threadpoolctl", "pyarrow"]

README = """GridSense anomaly snapshot {snapshot_id}
data_version {data_version}, exported {created_at} from code {git_sha}.

Train in Google Colab (CPU runtime is enough; a few minutes):
  1. Upload this whole folder to Google Drive, for example to MyDrive/gridsense/{snapshot_id}
  2. In a new Colab notebook, run these cells:
       from google.colab import drive; drive.mount('/content/drive')
       SNAP = '/content/drive/MyDrive/gridsense/{snapshot_id}'
       !pip install -q -r "$SNAP/requirements-train.txt"
       !cd "$SNAP/code" && python -B -m app.offline.train --snapshot "$SNAP" --out /content/drive/MyDrive/gridsense/models
  3. Download the printed folder MyDrive/gridsense/models/<model_id> (model.joblib and metadata.json).
Do not save the notebook's outputs anywhere in the repository.

On a laptop instead: pip install -r requirements-train.txt, then from code/:
  python -B -m app.offline.train --snapshot .. --out ../../models
"""


def environment() -> dict:
    return {"python": platform.python_version(),
            "packages": {p: metadata.version(p) for p in PACKAGES}}


def copy_code(folder: Path) -> dict[str, str]:
    from app.offline.snapshot import sha256_file
    out = {}
    for rel in CODE_FILES:
        src = APP_ROOT.parent / rel
        dst = folder / "code" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        out[rel] = sha256_file(dst)
    return out


def export(conn, out_dir: Path, git_sha: str, data_version: str) -> dict:
    """Write the snapshot under out_dir and return its manifest. An identical snapshot already there is kept."""
    from app.model import pipeline
    from app.offline.snapshot import FORMAT, MANIFEST, content_id, read_manifest, write_tables

    tables = pipeline.frames(conn)
    cid = content_id(tables)
    snapshot_id = f"anomaly-{data_version}-{cid}"
    folder = Path(out_dir) / snapshot_id
    if (folder / MANIFEST).is_file() and read_manifest(folder).get("content_id") == cid:
        return {**read_manifest(folder), "already_exported": True}
    tmp = Path(out_dir) / f".{snapshot_id}.partial"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    env = environment()
    manifest = {
        "format": FORMAT, "model": "anomaly-detector", "snapshot_id": snapshot_id, "content_id": cid,
        "data_version": data_version, "git_sha": git_sha,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "holdout_version": pipeline.HOLDOUT_VERSION, "window_days": pipeline.WINDOW_DAYS,
        "features": pipeline.FEATURES,
        "tables": write_tables(tables, tmp, pipeline.SOURCES),
        "code": copy_code(tmp),
        "environment": env,
        "train_command": "cd code && python -B -m app.offline.train --snapshot .. --out <folder for the model>",
    }
    (tmp / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (tmp / "requirements-train.txt").write_text(
        "".join(f"{p}=={v}\n" for p, v in env["packages"].items()), encoding="utf-8")
    (tmp / "README.txt").write_text(README.format(**manifest), encoding="utf-8")
    shutil.rmtree(folder, ignore_errors=True)
    tmp.rename(folder)
    return manifest


def main(argv: list[str] | None = None) -> dict:
    import psycopg
    from psycopg.rows import dict_row

    from app.core.config import get_settings
    from app.core.mlflow_rest import lineage

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="/tmp/offline", help="folder to write the snapshot folder into")
    args = ap.parse_args(argv)
    with psycopg.connect(get_settings().database_url, row_factory=dict_row) as conn:
        lin = lineage(conn)
        manifest = export(conn, Path(args.out), lin["git_sha"], lin["data_version"])
    folder = Path(args.out) / manifest["snapshot_id"]
    summary = {"snapshot_id": manifest["snapshot_id"], "folder": str(folder), "data_version": manifest["data_version"],
               "rows": {n: t["rows"] for n, t in manifest["tables"].items()},
               "already_exported": manifest.get("already_exported", False),
               "copy_out": f"docker compose cp anomaly-api:{folder.as_posix()}/. ./offline/{manifest['snapshot_id']}"}
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    main()
    sys.exit(0)
