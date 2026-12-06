"""A versioned snapshot of what the anomaly model trains on: one Parquet file per source plus manifest.json.

Layout of a snapshot folder (written by app/offline/export.py, read by app/offline/train.py):
    manifest.json               snapshot_id, data_version, git_sha, holdout_version, per table: file, rows, sha256,
                                columns and the SQL it came from; per code file: sha256; the package versions to train with
    data/<table>.parquet        the query results in app.model.pipeline.SOURCES
    code/app/...                the stack's own pipeline and training code, so Colab needs no repository clone
    requirements-train.txt      the exact package versions of the stack's image
    README.txt                  how to train from this folder

Only the standard library, pandas and pyarrow are used here: the module runs in Colab with no database or MLflow.
"""
import hashlib
import json
from pathlib import Path

import pandas as pd

MANIFEST = "manifest.json"
FORMAT = "gridsense-anomaly-snapshot-1"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


ID_DECIMALS = 9


def content_id(tables: dict[str, pd.DataFrame]) -> str:
    """A short hash of the tables' contents (row order and file encoding ignored). Two exports of the same data get the
    same id; a label added from the console changes it, even though the pipeline's data_version stays the same.
    Floats are compared to ID_DECIMALS places: Postgres adds the hourly readings in a different order on each query, so
    a daily sum can differ in its last bits (about 1e-14 kWh) between two exports of the same data. The files' sha256
    in the manifest still pin each export exactly."""
    h = hashlib.sha256()
    for name in sorted(tables):
        df = tables[name]
        h.update(name.encode())
        h.update(",".join(map(str, df.columns)).encode())
        if len(df):
            floats = df.select_dtypes("float").columns
            df = df.assign(**{c: df[c].round(ID_DECIMALS) for c in floats})
            rows = pd.util.hash_pandas_object(df.astype(str), index=False).sort_values().to_numpy()
            h.update(rows.tobytes())
    return h.hexdigest()[:10]


class SnapshotError(ValueError):
    """The snapshot is incomplete or a file does not match its checksum."""


def write_tables(tables: dict[str, pd.DataFrame], folder: Path, sources: dict[str, str]) -> dict:
    """Write each table to data/<name>.parquet; return the manifest's `tables` block (file, rows, sha256, columns)."""
    (folder / "data").mkdir(parents=True, exist_ok=True)
    out = {}
    for name, df in tables.items():
        path = folder / "data" / f"{name}.parquet"
        df.to_parquet(path, index=False, engine="pyarrow")
        out[name] = {"file": f"data/{name}.parquet", "rows": len(df), "sha256": sha256_file(path),
                     "columns": {c: str(t) for c, t in df.dtypes.items()}, "source": " ".join(sources[name].split())}
    return out


def read_manifest(folder: Path) -> dict:
    path = Path(folder) / MANIFEST
    if not path.is_file():
        raise SnapshotError(f"{path} not found: point --snapshot at the folder that holds manifest.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("format") != FORMAT:
        raise SnapshotError(f"unknown snapshot format {manifest.get('format')!r}, expected {FORMAT!r}")
    return manifest


def read_tables(folder: Path) -> tuple[dict[str, pd.DataFrame], dict]:
    """Every table of the snapshot, after checking each file's sha256 and row count against the manifest."""
    folder = Path(folder)
    manifest = read_manifest(folder)
    tables, problems = {}, []
    for name, meta in manifest["tables"].items():
        path = folder / meta["file"]
        if not path.is_file():
            problems.append(f"{meta['file']} missing")
            continue
        if sha256_file(path) != meta["sha256"]:
            problems.append(f"{meta['file']} does not match its sha256 (changed or damaged in transfer)")
            continue
        df = pd.read_parquet(path, engine="pyarrow")
        if len(df) != meta["rows"]:
            problems.append(f"{meta['file']} has {len(df)} rows, the manifest says {meta['rows']}")
        tables[name] = df
    if problems:
        raise SnapshotError("snapshot check failed: " + "; ".join(problems))
    return tables, manifest
