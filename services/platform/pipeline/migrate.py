"""Schema migrations (brief section 8.1: "PostgreSQL schema from the data contract, with migrations").

Run:  python -m pipeline.migrate            (Compose runs it as the one-off `migrate` service before the APIs start)
Applies infra/db/migrations/NNNN_name.sql in order, each once, each in its own transaction, and records it in
schema_migrations with a checksum. Editing a migration that already ran is refused: add a new one instead.
Needs the database owner's credentials (MIGRATE_DATABASE_URL); the services' own users cannot change the schema.
"""
from __future__ import annotations

import hashlib
import logging
import os
import sys
from pathlib import Path

import psycopg

log = logging.getLogger("migrate")
DIR = Path(os.environ.get("MIGRATIONS_DIR", "/migrations"))


def pending(applied: dict[str, str], files: list[Path]) -> list[Path]:
    out = []
    for f in files:
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        if f.name in applied:
            if applied[f.name] != digest:
                raise RuntimeError(f"{f.name} changed after it was applied; write a new migration instead")
            continue
        out.append(f)
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    url = os.environ["MIGRATE_DATABASE_URL"]
    files = sorted(DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                          name TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
        conn.execute("GRANT SELECT ON schema_migrations TO app_rw, pipeline")
        applied = dict(conn.execute("SELECT name, checksum FROM schema_migrations").fetchall())
        todo = pending(applied, files)
        for f in todo:
            with conn.transaction():
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (name, checksum) VALUES (%s, %s)",
                             (f.name, hashlib.sha256(f.read_bytes()).hexdigest()))
            log.info("applied %s", f.name)
    log.info("schema up to date: %d applied now, %d in total", len(todo), len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
