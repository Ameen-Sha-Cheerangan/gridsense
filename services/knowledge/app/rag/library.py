"""The documents behind the index: the PDFs shipped in DOCS_DIR plus the PDFs uploaded through POST /documents.

Uploaded files and their registrations are kept in Postgres (table knowledge_documents, migration 0004), so a restart
keeps them. The library is built once in the lifespan handler, in a background thread (app/main.py):
  1. read the PDFs in DOCS_DIR and build the index: questions can be answered from here on;
  2. read the uploaded PDFs from the database, retrying until it answers, and rebuild: /ready turns 200.
An upload is parsed once, added, and the index is rebuilt whole (build_index() takes milliseconds; only reading PDFs
is slow), so a new document is answerable at once, without a rebuild of the image or a restart.

Versions: when two versions of one document are both marked current, only the highest stays current and the others
are treated as superseded, so uploading SOP-02 v3.0 retires v2.0 from answers without touching any file.
"""
import io
import logging
import re
import threading
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

from app.rag.engine import CHUNK_WORDS, OVERLAP_WORDS, Index, Passage, build_index, parse_document, tokens

log = logging.getLogger("library")
Source = tuple[dict, list[Passage]]          # (document metadata, its passages) as parse_document() returns them


class IndexNotReady(Exception):
    """The index is still being built, or the build failed."""


def read_pdf(data: bytes | Path) -> list[str]:
    """Text of each page. Raises ValueError for a file that is not a readable PDF."""
    from pypdf import PdfReader              # imported here so tests of the search need no PDFs
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data) if isinstance(data, bytes) else data)
        return [pg.extract_text() or "" for pg in reader.pages]
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as e:
        raise ValueError(f"not a readable PDF ({type(e).__name__})") from e


def load_dir(docs_dir: str, cap: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> list[Source]:
    """Parse every PDF in a folder (the shipped documents)."""
    return [parse_document(read_pdf(f), f.stem, cap, overlap) for f in sorted(Path(docs_dir).glob("*.pdf"))]


def index_from_dir(docs_dir: str, version: str = "dev", cap: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS) -> Index:
    """The index of a folder of PDFs, built the way the service builds it (evaluation and scripts)."""
    lib = Library(version, cap, overlap)
    lib.add(load_dir(docs_dir, cap, overlap))
    return lib.index


def relabel(source: Source, **meta) -> Source:
    """The same document under its registered details (doc_id, title, version, effective, status); the terms of
    each passage are recomputed, because the title is part of them."""
    doc, ps = source
    out = [replace(p, **meta) for p in ps]
    for p in out:
        p.terms = Counter(tokens(p.text + " " + p.title))
    return {**doc, **meta}, out


def _version_key(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else -1 for x in re.split(r"[.\-]", v or ""))


def resolve_versions(sources: list[Source]) -> tuple[list[dict], list[Passage]]:
    """Documents and passages with their effective status: of several current versions of one document, only the
    highest stays current; the rest are superseded (and filtered out of answers unless asked for)."""
    newest: dict[str, str] = {}
    for doc, _ in sources:
        if doc["status"] == "current":
            best = newest.get(doc["doc_id"])
            if best is None or _version_key(doc["version"]) > _version_key(best):
                newest[doc["doc_id"]] = doc["version"]
    docs, passages = [], []
    for doc, ps in sources:
        retired = doc["status"] == "current" and newest[doc["doc_id"]] != doc["version"]
        docs.append({**doc, "status": "superseded"} if retired else doc)
        passages += [replace(p, status="superseded") for p in ps] if retired else ps
    return docs, passages


class Library:
    def __init__(self, version: str = "dev", cap: int = CHUNK_WORDS, overlap: int = OVERLAP_WORDS):
        self.version, self.cap, self.overlap = version, cap, overlap
        self.sources: list[Source] = []
        self.index: Index | None = None
        self.state = "building"              # building -> ready (shipped documents indexed) | failed
        self.uploads = "pending"             # pending -> loaded (uploaded documents read from the database)
        self.error: str | None = None
        self.wait_s = 30.0                   # how long a question waits for the first build before a 503
        self._lock = threading.Lock()
        self._ready = threading.Event()

    @classmethod
    def of(cls, index: Index) -> "Library":
        """A library around an index that is already built (tests and scripts)."""
        lib = cls(index.version)
        lib.sources = [(d, [p for p in index.passages if p.doc_id == d["doc_id"] and p.version == d["version"]])
                       for d in index.docs]
        lib.index, lib.state, lib.uploads = index, "ready", "loaded"
        lib._ready.set()
        return lib

    # --- reading -------------------------------------------------------------------------------------------------
    def get(self) -> Index:
        """The current index; waits for the first build at most `wait_s` seconds."""
        if not self._ready.wait(self.wait_s) or self.index is None:
            raise IndexNotReady(self.error or "the document index is still being built")
        return self.index

    @property
    def complete(self) -> bool:
        """Shipped and uploaded documents are both in the index (what /ready reports)."""
        return self.state == "ready" and self.uploads == "loaded"

    def has(self, doc_id: str, version: str) -> bool:
        return any(d["doc_id"] == doc_id and d["version"] == version for d, _ in self.sources)

    def status_of(self, doc_id: str, version: str) -> str | None:
        """Effective status of one indexed document version (after resolve_versions)."""
        for d in (self.index.docs if self.index else []):
            if d["doc_id"] == doc_id and d["version"] == version:
                return d["status"]
        return None

    # --- building ------------------------------------------------------------------------------------------------
    def _rebuild(self) -> None:
        docs, passages = resolve_versions(self.sources)
        self.index = build_index(passages, docs, version=self.version)

    def add(self, sources: list[Source]) -> None:
        """Add parsed documents and swap in a rebuilt index (requests in flight keep the old one)."""
        with self._lock:
            self.sources = self.sources + [s for s in sources if not self.has(s[0]["doc_id"], s[0]["version"])]
            self._rebuild()

    def parse(self, pages: list[str], fallback_id: str) -> Source:
        return parse_document(pages, fallback_id, self.cap, self.overlap)

    def build(self, docs_dir: str) -> None:
        """Step 1: the shipped documents."""
        try:
            self.add(load_dir(docs_dir, self.cap, self.overlap))
            self.state = "ready"
            log.info("index %s built: %d documents, %d passages", self.version, len(self.index.docs),
                     len(self.index.passages))
        except Exception as e:                # a broken file must not take the service down: report it on /ready
            self.state, self.error = "failed", f"index build failed: {type(e).__name__}: {e}"[:300]
            log.exception("index build failed")
        finally:
            self._ready.set()

    def load_uploads(self, rows: list[dict]) -> None:
        """Step 2: uploaded documents, from knowledge_documents rows with their PDF bytes."""
        sources = []
        for r in rows:
            try:
                parsed = self.parse(read_pdf(bytes(r["pdf"])), r["doc_id"])
            except ValueError:
                log.warning("stored document %s v%s is not readable; skipped", r["doc_id"], r["version"])
                continue
            sources.append(relabel(parsed, **{k: r[k] for k in ("doc_id", "title", "version", "effective", "status")}))
        self.add(sources)
        self.uploads = "loaded"

    def start(self, docs_dir: str, fetch_uploads, retry_s: float = 5.0) -> threading.Thread:
        """Build in the background: shipped documents, then uploads (fetch_uploads() reads them from the database,
        retried every `retry_s` seconds while the database is down)."""
        def run():
            self.build(docs_dir)
            while self.state == "ready":
                try:
                    self.load_uploads(fetch_uploads())
                    return
                except Exception as e:
                    log.warning("uploaded documents not loaded yet (%s); retrying in %.0f s", type(e).__name__, retry_s)
                    time.sleep(retry_s)

        t = threading.Thread(target=run, name="index-build", daemon=True)
        t.start()
        return t
