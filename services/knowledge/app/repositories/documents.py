"""All SQL the knowledge API runs: document registrations and uploaded PDFs (table knowledge_documents, migration 0004).

A registration without a file has status 'pending_ingest' and the id DOC-<n>. An upload stores the PDF itself
(BYTEA: the files are a few kilobytes, and one place to back up is simpler than a volume next to the database).
"""
import json

COLUMNS = ("COALESCE(doc_id, 'DOC-' || lpad(id::text, 3, '0')) AS doc_id, id, title, version, effective, status, "
           "pdf IS NOT NULL AS has_file")


def pending(conn) -> list[dict]:
    """Registrations still waiting for their file."""
    return conn.execute(f"SELECT {COLUMNS} FROM knowledge_documents WHERE pdf IS NULL ORDER BY id").fetchall()


def find(conn, title: str, version: str) -> dict | None:
    return conn.execute(f"SELECT {COLUMNS} FROM knowledge_documents WHERE title = %s AND version = %s",
                        (title, version)).fetchone()


def register(conn, title: str, version: str, effective: str | None, actor: str) -> dict:
    """A registration without a file. The caller checks for a duplicate first (the table is unique on title and
    version, so a race ends in a UniqueViolation rather than two rows)."""
    return conn.execute(
        f"INSERT INTO knowledge_documents (title, version, effective, status, registered_by) "
        f"VALUES (%s, %s, %s, 'pending_ingest', %s) RETURNING {COLUMNS}",
        (title, version, effective, actor)).fetchone()


def attach_file(conn, row_id: int, *, doc_id: str, effective: str | None, status: str, filename: str | None,
                sha256: str, pdf: bytes, pages: int, passages: int) -> None:
    conn.execute(
        "UPDATE knowledge_documents SET doc_id = %s, effective = %s, status = %s, filename = %s, sha256 = %s, "
        "pdf = %s, pages = %s, passages = %s, indexed_at = now() WHERE id = %s",
        (doc_id, effective, status, filename, sha256, pdf, pages, passages, row_id))


def uploads(conn) -> list[dict]:
    """Every uploaded document with its file, oldest first (read at start-up to rebuild the index)."""
    return conn.execute(
        "SELECT doc_id, title, version, effective, status, pdf FROM knowledge_documents "
        "WHERE pdf IS NOT NULL ORDER BY id").fetchall()


def audit(conn, actor: str, action: str, obj: str, request_id: str | None, detail: dict) -> None:
    conn.execute("INSERT INTO audit_log (actor, action, object, request_id, detail) VALUES (%s, %s, %s, %s, %s)",
                 (actor, action, obj, request_id, json.dumps(detail)))
