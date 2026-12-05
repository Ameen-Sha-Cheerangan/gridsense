"""Where the raw CSVs live: Azure Blob Storage (Azurite locally), or a plain folder when no storage is configured.

Blob layout (brief Figure 1, object storage; Figure 2, raw zone):
    gridsense-raw/current/<name>                    the files the next pipeline run reads
    gridsense-raw/history/<UTC time>/<name>         the version an upload replaced (kept, never overwritten)
    gridsense-processed/runs/<run_id>/manifest.json the exact files and checksums a run read  (data lineage)
    gridsense-processed/runs/<run_id>/quarantine.csv rows that run set aside, with reasons
    gridsense-processed/runs/<run_id>/data_quality_report.md

<name> is a path such as "meters.csv" or "meter_readings/2024-07.csv.gz". The same code runs against real Azure by
changing AZURE_STORAGE_CONNECTION_STRING.

Command line (inside the platform image):
    python -m pipeline.raw_store seed /data/raw      upload every local file that is not in storage yet
    python -m pipeline.raw_store list
"""
from __future__ import annotations

import hashlib
import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("raw_store")
logging.getLogger("azure").setLevel(logging.WARNING)      # the SDK logs every HTTP request at INFO

RAW_CONTAINER = os.environ.get("BLOB_RAW_CONTAINER", "gridsense-raw")
PROCESSED_CONTAINER = os.environ.get("BLOB_PROCESSED_CONTAINER", "gridsense-processed")
CURRENT, HISTORY = "current/", "history/"
RAW_SUFFIXES = (".csv", ".csv.gz")


@dataclass
class RawFile:
    name: str
    size: int
    modified: datetime | None
    md5: str | None = None


def is_raw_name(name: str) -> bool:
    """Only CSVs, no absolute paths or '..'. Folders are allowed one level deep (meter_readings/2024-07.csv.gz)."""
    parts = name.split("/")
    return (name.endswith(RAW_SUFFIXES) and not name.startswith("/") and ".." not in parts
            and 1 <= len(parts) <= 2 and all(parts))


class LocalStore:
    """A folder: used by unit tests and when running outside Docker without storage."""
    kind = "local"

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def list(self, prefix: str = "") -> list[RawFile]:
        out = []
        for p in sorted(self.root.rglob("*")):
            name = p.relative_to(self.root).as_posix()
            if p.is_file() and is_raw_name(name) and name.startswith(prefix):
                st = p.stat()
                out.append(RawFile(name, st.st_size, datetime.fromtimestamp(st.st_mtime, timezone.utc)))
        return out

    def read(self, name: str) -> bytes:
        return (self.root / name).read_bytes()

    def write(self, name: str, data: bytes) -> RawFile:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return RawFile(name, len(data), datetime.now(timezone.utc))

    def save_run_output(self, run_id: str, name: str, data: bytes) -> str | None:
        return None                                    # the report is still written to REPORT_PATH


class BlobStore:
    kind = "blob"

    def __init__(self, connection_string: str):
        from azure.storage.blob import BlobServiceClient
        # Few retries and a short connect timeout: an unreachable account fails in seconds, not minutes.
        self.service = BlobServiceClient.from_connection_string(connection_string, retry_total=3, connection_timeout=5)
        self.raw = self._container(RAW_CONTAINER)
        self.processed = self._container(PROCESSED_CONTAINER)

    def _container(self, name: str):
        from azure.core.exceptions import ResourceExistsError
        c = self.service.get_container_client(name)
        try:
            c.create_container()
        except ResourceExistsError:
            pass
        return c

    def list(self, prefix: str = "") -> list[RawFile]:
        out = []
        for b in self.raw.list_blobs(name_starts_with=CURRENT + prefix):
            md5 = b.content_settings.content_md5
            out.append(RawFile(b.name[len(CURRENT):], b.size, b.last_modified, md5.hex() if md5 else None))
        return sorted(out, key=lambda f: f.name)

    def read(self, name: str) -> bytes:
        return self.raw.download_blob(CURRENT + name).readall()

    def write(self, name: str, data: bytes) -> RawFile:
        """Upload to current/. If a file of that name exists, it is first copied to history/<time>/ (kept)."""
        from azure.storage.blob import ContentSettings
        blob = self.raw.get_blob_client(CURRENT + name)
        if blob.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            self.raw.get_blob_client(f"{HISTORY}{stamp}/{name}").upload_blob(blob.download_blob().readall(), overwrite=False)
        blob.upload_blob(data, overwrite=True,
                         content_settings=ContentSettings(content_md5=bytearray(hashlib.md5(data).digest())))
        props = blob.get_blob_properties()
        return RawFile(name, props.size, props.last_modified, hashlib.md5(data).hexdigest())

    def save_run_output(self, run_id: str, name: str, data: bytes) -> str:
        path = f"runs/{run_id}/{name}"
        self.processed.get_blob_client(path).upload_blob(data, overwrite=True)
        return f"{PROCESSED_CONTAINER}/{path}"


def open_store() -> LocalStore | BlobStore:
    conn = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
    if conn:
        return BlobStore(conn)
    return LocalStore(os.environ.get("RAW_DATA_DIR", "/data/raw"))


def seed(store, folder: str | Path) -> dict:
    """Upload every local raw file that storage does not have yet. Never overwrites: safe on every start."""
    local = LocalStore(folder)
    have = {f.name for f in store.list()}
    added = []
    for f in local.list():
        if f.name not in have:
            store.write(f.name, local.read(f.name))
            added.append(f.name)
    return {"added": added, "already_there": len(have)}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    store = open_store()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "seed":
        out = seed(store, sys.argv[2] if len(sys.argv) > 2 else "/data/raw")
        log.info("seed into %s storage: %d added, %d already there", store.kind, len(out["added"]), out["already_there"])
    else:
        for f in store.list():
            print(f"{f.size:>12,}  {f.modified:%Y-%m-%d %H:%M}  {f.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
