"""Raw CSV uploads into the raw zone (blob storage), checked before they can reach the pipeline.

A file is accepted only if it is one the pipeline already reads (same name, or a new month in meter_readings/), it
is a readable CSV (gzip if named .gz), it has at least one data row, and its header has every column of the file it
replaces. Row-level problems are not checked here: the pipeline quarantines bad rows with a reason, as before.
"""
from __future__ import annotations

import csv
import gzip
import io

from pipeline import raw_store

MAX_BYTES = 50 * 1024 * 1024


class RejectedUpload(ValueError):
    pass


def header_of(name: str, data: bytes) -> list[str]:
    try:
        text = gzip.decompress(data) if name.endswith(".gz") else data
        rows = csv.reader(io.StringIO(text[:1 << 20].decode("utf-8-sig")))
        header = next(rows, None)
        first = next(rows, None)
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise RejectedUpload(f"not a readable {'gzip ' if name.endswith('.gz') else ''}CSV: {e}") from e
    if not header or not any(h.strip() for h in header):
        raise RejectedUpload("the file has no header row")
    if first is None:
        raise RejectedUpload("the file has a header but no data rows")
    return [h.strip() for h in header]


def reference_for(store, name: str) -> str | None:
    """The file whose columns an upload must keep: the same name, else a sibling in the same folder."""
    files = [f.name for f in store.list()]
    if name in files:
        return name
    folder = name.rsplit("/", 1)[0] + "/" if "/" in name else None
    siblings = [f for f in files if folder and f.startswith(folder)]
    return siblings[-1] if siblings else None


def check(store, name: str, data: bytes) -> dict:
    if not raw_store.is_raw_name(name):
        raise RejectedUpload("name must be a .csv or .csv.gz file, at most one folder deep, e.g. "
                             "'meters.csv' or 'meter_readings/2024-10.csv.gz'")
    if len(data) > MAX_BYTES:
        raise RejectedUpload(f"file is {len(data) / 2**20:.1f} MB; the limit is {MAX_BYTES // 2**20} MB")
    header = header_of(name, data)
    ref = reference_for(store, name)
    if ref is None:
        known = sorted({f.name.split("/")[0] + ("/…" if "/" in f.name else "") for f in store.list()})
        raise RejectedUpload(f"the pipeline does not read '{name}'. Known files: {', '.join(known)}")
    expected = header_of(ref, store.read(ref))
    missing = [c for c in expected if c not in header]
    if missing:
        raise RejectedUpload(f"missing columns {missing} (expected the columns of {ref}: {expected})")
    return {"columns": header, "checked_against": ref, "replaces": ref == name}


def upload(store, name: str, data: bytes) -> dict:
    info = check(store, name, data)
    f = store.write(name, data)
    return {**info, "name": f.name, "size": f.size, "modified": f.modified, "md5": f.md5,
            "storage": store.kind, "kept_previous": info["replaces"] and store.kind == "blob"}


def listing(store) -> dict:
    return {"source": store.kind,
            "container": raw_store.RAW_CONTAINER if store.kind == "blob" else None,
            "items": [{"name": f.name, "size": f.size, "modified": f.modified, "md5": f.md5} for f in store.list()]}
