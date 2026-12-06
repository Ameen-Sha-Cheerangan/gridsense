"""Plan item A12: the index built in the lifespan and checked by /ready, documents uploaded and kept in Postgres,
the version from MODEL_VERSION, hand-offs followed (the hazard question cites SOP-03)."""
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import routes
from app.core.config import get_settings
from app.main import app
from app.rag.engine import answer, build_index, handoffs, parse_document, retrieve
from app.rag.library import Library, index_from_dir
from tests.conftest import FakePool, auth
from tests.pdfs import make_pdf
from tests.test_knowledge import OTHER, PAGE

DOCS = Path(__file__).resolve().parents[3] / "data" / "raw" / "documents"
SOP11 = PAGE.replace("SOP-09", "SOP-11").replace("Test Procedure", "Tree Trimming").replace(
    "1.1 Inspect every pole-mounted transformer every 6 months.",
    "1.1 Trim trees within 3 metres of an 11 kV line every 12 months.")
HANDOFF = OTHER.replace("SOP-10", "SOP-12").replace(
    "1.1 Billing complaints are resolved in 15 working days.",
    "1.1 Ask whether a pole-mounted transformer is leaking oil. Any such report is handled under SOP-09.")


def registration(doc_id="DOC-001", title="SOP-11 Tree Trimming", version="1.0", has_file=False):
    return {"doc_id": doc_id, "id": int(doc_id[-3:]) if doc_id.startswith("DOC-") else 7, "title": title,
            "version": version, "effective": None, "status": "pending_ingest", "has_file": has_file}


def library(*pages, version="dev"):
    lib = Library(version)
    lib.add([parse_document([p], f"doc{i}") for i, p in enumerate(pages)])
    lib.state, lib.uploads = "ready", "loaded"
    lib._ready.set()
    return lib


def upload(client, pdf: bytes, title="SOP-11 Tree Trimming", version="2.0", role="admin"):
    return client.post("/api/v1/documents", headers=auth(role), files={"file": ("doc.pdf", pdf, "application/pdf")},
                       data={"title": title, "version": version})


# --- index built in the lifespan, version from MODEL_VERSION, /ready ---------------------------------------------

@pytest.fixture
def fresh_settings(monkeypatch, tmp_path):
    """A client whose lifespan builds the index from a folder holding one PDF, under a chosen MODEL_VERSION."""
    (tmp_path / "sop-09.pdf").write_bytes(make_pdf(PAGE))
    monkeypatch.setenv("DOCS_DIR", str(tmp_path))
    monkeypatch.setattr("app.main.open_pool", lambda dsn: FakePool())

    def start(version):
        monkeypatch.setenv("MODEL_VERSION", version)
        get_settings.cache_clear()
        return TestClient(app)
    yield start
    get_settings.cache_clear()


def _wait_complete(lib, seconds=10):
    end = time.time() + seconds
    while not lib.complete and time.time() < end:
        time.sleep(0.02)
    return lib.complete


@pytest.mark.parametrize("version", ["hybrid-bm25-lsa-2", "bumped-3"])
def test_lifespan_builds_the_index_and_answers_carry_model_version(fresh_settings, version):
    with fresh_settings(version) as client:
        assert _wait_complete(app.state.library)
        r = client.post("/api/v1/ask", headers=auth("engineer"), json={"question": "earthing resistance limit"})
        assert r.status_code == 200 and r.json()["index_version"] == version
        assert r.json()["citations"][0]["document"] == "SOP-09 v2.0"
        info = client.get("/model-info").json()
        assert info["model_version"] == info["index"]["version"] == version
        assert info["index"]["documents"] == 1 and info["index"]["state"] == "ok"


def test_ready_waits_for_the_index(client):
    app.state.library = Library("v")                                       # not built yet
    r = client.get("/ready")
    assert r.status_code == 503 and r.json() == {"status": "not_ready", "database": "ok", "index": "building"}
    app.state.library = library(PAGE)
    app.state.library.uploads = "pending"                                  # shipped documents only
    assert client.get("/ready").json()["index"] == "loading_uploads"
    app.state.library.uploads = "loaded"
    r = client.get("/ready")
    assert r.status_code == 200 and r.json() == {"status": "ready", "database": "ok", "index": "ok"}


def test_questions_wait_for_the_index_then_get_503(client):
    app.state.library = Library("v")
    app.state.library.wait_s = 0.01
    r = client.post("/api/v1/ask", headers=auth("engineer"), json={"question": "earthing resistance limit"})
    assert r.status_code == 503 and "still being built" in r.json()["message"]


def test_a_broken_build_is_reported_not_fatal(tmp_path):
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-1.4 this is not really a pdf")
    lib = Library("v")
    lib.build(str(tmp_path))
    assert lib.state == "failed" and "index build failed" in lib.error and lib._ready.is_set()


def test_empty_corpus_refuses():
    a = answer(build_index([], []), "How often is a transformer inspected?")
    assert a["refused"] and a["citations"] == []


# --- uploads: indexed at once, kept in Postgres -------------------------------------------------------------------

def test_upload_is_answerable_at_once(client, conn):
    app.state.library = lib = library(PAGE)
    conn.rows = [[], [registration()]]                                      # find: none; register returns the row
    r = upload(client, make_pdf(SOP11))
    assert r.status_code == 201, r.text
    assert r.json() == {"doc_id": "SOP-11", "title": "SOP-11 Tree Trimming", "version": "2.0",
                        "effective": "2025-01-01", "status": "current"}
    stored = [s for s in conn.sql if "UPDATE knowledge_documents" in s]
    assert stored and any("document_uploaded" in str(s) or "audit_log" in s for s in conn.sql)
    a = client.post("/api/v1/ask", headers=auth("engineer"), json={"question": "How close can trees be to a line?"})
    assert a.json()["citations"][0]["document"] == "SOP-11 v2.0" and "3 metres" in a.json()["answer"]
    assert lib.index.version == "dev" and len(lib.index.docs) == 2


def test_upload_completes_a_pending_registration(client, conn):
    app.state.library = library(PAGE)
    conn.rows = [[registration(version="2.0")]]                            # find: the registration, no file yet
    r = upload(client, make_pdf(SOP11))
    assert r.status_code == 201 and r.json()["doc_id"] == "SOP-11"
    assert not any("INSERT INTO knowledge_documents" in s for s in conn.sql)


def test_upload_without_document_line_is_split_by_page(client, conn):
    app.state.library = library(PAGE)
    conn.rows = [[], [registration("DOC-004", "Vegetation note", "1.0")]]
    plain = "Vegetation note\nKeep tree branches at least 3 metres from overhead lines.\nInspect each span yearly."
    r = upload(client, make_pdf(plain), title="Vegetation note", version="1.0")
    assert r.status_code == 201 and r.json()["doc_id"] == "DOC-004" and r.json()["status"] == "current"
    a = client.post("/api/v1/ask", headers=auth("engineer"), json={"question": "How far must tree branches be kept?"})
    c = a.json()["citations"][0]
    assert c["document"] == "DOC-004 v1.0" and c["section"] == "page 1"


@pytest.mark.parametrize("pdf,version,status,words", [
    (b"just text", "2.0", 422, "not a PDF"),
    (b"%PDF-1.4 broken", "2.0", 422, "not a readable PDF"),
    (make_pdf(SOP11), "3.0", 422, "the file says version 2.0"),
    (make_pdf(PAGE), "2.0", 409, "already in the index"),                  # SOP-09 v2.0 is a shipped document
])
def test_upload_rejections(client, conn, pdf, version, status, words):
    app.state.library = library(PAGE)
    conn.rows = [[], [registration(version=version)]]
    r = upload(client, pdf, version=version)
    assert r.status_code == status and words in r.json()["message"]
    assert not any("UPDATE knowledge_documents" in s for s in conn.sql)


def test_upload_too_large_and_wrong_role(client, conn, monkeypatch):
    app.state.library = library(PAGE)
    monkeypatch.setattr(routes, "MAX_UPLOAD_BYTES", 100)
    assert upload(client, make_pdf(SOP11)).status_code == 413
    assert upload(client, make_pdf(SOP11), role="engineer").status_code == 403
    r = client.post("/api/v1/documents", headers=auth("admin"), files={"other": ("x.txt", b"x")},
                    data={"title": "t", "version": "1"})
    assert r.status_code == 422 and "file" in r.json()["message"]


def test_duplicate_registration_and_upload_are_409(client, conn):
    app.state.library = library(PAGE)
    conn.rows = [[registration()]]
    r = client.post("/api/v1/documents", headers=auth("admin"), json={"title": "SOP-11 Tree Trimming", "version": "1.0"})
    assert r.status_code == 409
    conn.rows = [[registration(version="2.0", has_file=True)]]
    assert upload(client, make_pdf(SOP11)).status_code == 409


def test_restart_keeps_uploaded_and_registered_documents(client, conn):
    """What the lifespan does at start: shipped PDFs, then the stored uploads; pending registrations are listed."""
    lib = library(PAGE)
    lib.load_uploads([{"doc_id": "SOP-11", "title": "SOP-11 Tree Trimming", "version": "2.0",
                       "effective": "2025-01-01", "status": "current", "pdf": make_pdf(SOP11)}])
    app.state.library = lib
    conn.rows = [[registration("DOC-002", "SOP-12 Storm Plan", "1.0")]]
    items = client.get("/api/v1/documents", headers=auth("engineer")).json()["items"]
    assert [(d["doc_id"], d["status"]) for d in items] == [("SOP-09", "current"), ("SOP-11", "current"),
                                                            ("DOC-002", "pending_ingest")]
    a = client.post("/api/v1/ask", headers=auth("engineer"), json={"question": "How close can trees be to a line?"})
    assert a.json()["citations"][0]["document"] == "SOP-11 v2.0"


def test_a_newer_current_version_supersedes_the_older_one(client, conn):
    app.state.library = library(PAGE)
    conn.rows = [[], [registration(title="Test Procedure", version="3.0")]]
    v3 = PAGE.replace("Version 2.0", "Version 3.0").replace("6 months", "4 months")
    r = upload(client, make_pdf(v3), title="Test Procedure", version="3.0")
    assert r.status_code == 201 and r.json()["status"] == "current"
    conn.rows = [[]]
    docs = {(d["doc_id"], d["version"]): d["status"]
            for d in client.get("/api/v1/documents", headers=auth("engineer")).json()["items"]}
    assert docs == {("SOP-09", "2.0"): "superseded", ("SOP-09", "3.0"): "current"}
    a = client.post("/api/v1/ask", headers=auth("engineer"),
                    json={"question": "How often is a pole-mounted transformer inspected?"}).json()
    assert "4 months" in a["answer"] and all(c["document"] == "SOP-09 v3.0" for c in a["citations"])


# --- hand-offs ------------------------------------------------------------------------------------------------------

def test_handoff_detection_is_narrow():
    assert handoffs("Any such report is handled under SOP-03.", "SOP-01") == ("SOP-03",)
    assert handoffs("If one has, do not re-energise and follow SOP-03.", "SOP-02") == ("SOP-03",)
    assert handoffs("These targets are stricter than the maximum times permitted by STD-01.", "SOP-02") == ()
    assert handoffs("Handled under SOP-01 itself.", "SOP-01") == ()


def test_a_handoff_puts_the_referenced_procedure_first():
    lib = library(PAGE, HANDOFF)
    hits = retrieve(lib.index, "A pole-mounted transformer is leaking oil, what is done?")
    labels = [h["passage"].label for h in hits]
    assert labels[:2] == ["SOP-09 v2.0 §1.1 p1", "SOP-12 v2.0 §1.1 p1"]     # the procedure, then the hand-off
    assert hits[0]["via"] == "SOP-12 v2.0 §1.1 p1"
    only = retrieve(lib.index, "A pole-mounted transformer is leaking oil, what is done?", {"doc_ids": ["SOP-12"]})
    assert all(h["passage"].doc_id == "SOP-12" for h in only)              # filters still hold


@pytest.mark.skipif(not DOCS.exists(), reason="shipped documents not present")
def test_fallen_wire_question_cites_sop_03():
    index = index_from_dir(str(DOCS))
    for q in ("What do I do if there is a fallen wire?", "How far away should people stay from a fallen conductor?"):
        a = answer(index, q)
        assert not a["refused"] and a["citations"][0]["document"].startswith("SOP-03"), (q, a["citations"])
