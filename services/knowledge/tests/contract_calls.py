"""Calls used by tests/test_contract.py: one per operation with a JSON success body, and a few failures whose body
must be the error envelope. Each call takes pytest's `request` and returns the response.
GET /ask/stream sends text/event-stream, not JSON; its events are tested in test_knowledge.py."""
from datetime import datetime, timezone

from app.main import app
from app.rag.engine import build_index, parse_document
from app.rag.library import Library
from tests.conftest import auth
from tests.pdfs import make_pdf

PUBLIC: set[str] = set()                     # /api/ paths that need no token
PAGE = """GridSense Distribution Co.  |  SOP-09  Test Procedure  |  Version 2.0
Fictional training document. Not a real regulation or procedure. Page 1
Test ProcedureDocument SOP-09 | Version 2.0 | Effective 2025-01-01 | Status: Current
1. Inspection
1.1 Inspect every pole-mounted transformer every 6 months.
2. Earthing
2.1 Earthing resistance should be below 5 ohms, measured in dry weather."""
PENDING = {"doc_id": "DOC-001", "id": 1, "title": "SOP-11 Tree Trimming", "version": "1.0", "effective": "2026-12-01",
           "status": "pending_ingest", "has_file": False}


def _client(request, rows=()):
    """The test client serving PAGE's index; `rows` are what the fake database returns, query by query."""
    doc, passages = parse_document([PAGE], "sop-09")
    client = request.getfixturevalue("client")
    app.state.library = Library.of(build_index(passages, [doc]))      # the next client's lifespan replaces it
    request.getfixturevalue("conn").rows = list(rows)
    return client


def ask(request):
    return _client(request).post("/api/v1/ask", headers=auth("engineer"),
                                 json={"question": "What is the earthing resistance limit?", "filters": {}})


def ask_refused(request):
    """A refusal has no answer text; the body must still match the contract."""
    return _client(request).post("/api/v1/ask", headers=auth("engineer"),
                                 json={"question": "What is the canteen menu on Friday?"})


def documents(request):
    """Indexed documents, then a registration still waiting for its file (from the database)."""
    return _client(request, [[PENDING]]).get("/api/v1/documents", headers=auth("engineer"))


def add_document(request):
    """JSON: details only, kept in Postgres with status pending_ingest (find: none; insert returns the row)."""
    return _client(request, [[], [PENDING]]).post(
        "/api/v1/documents", headers=auth("admin"),
        json={"title": "SOP-11 Tree Trimming", "version": "1.0", "effective": "2026-12-01"})


def upload_document(request):
    """multipart/form-data with the PDF: indexed at once, same response shape."""
    pdf = make_pdf(PAGE.replace("SOP-09", "SOP-11").replace("Test Procedure", "Tree Trimming"))
    return _client(request, [[], [PENDING]]).post(
        "/api/v1/documents", headers=auth("admin"), files={"file": ("sop-11.pdf", pdf, "application/pdf")},
        data={"title": "SOP-11 Tree Trimming", "version": "2.0"})


def wrong_role(request):
    return _client(request).post("/api/v1/documents", headers=auth("engineer"), json={"title": "x", "version": "1"})


ANSWER = {"answer": "Earthing resistance should be below 5 ohms, measured in dry weather. [SOP-09 §2.1]",
          "refused": False, "reason": None,
          "citations": [{"document": "SOP-09 v2.0", "section": "2.1", "page": 1, "score": 0.8,
                         "snippet": "Earthing resistance should be below 5 ohms, measured in dry weather.",
                         "effective": "2025-01-01", "verified": True}],
          "index_version": "dev", "generation": {"mode": "quote", "model": None, "prompt_version": None,
                                                 "fallback": "no_key", "unsupported_claims": 0}}


def ask_feedback(request):
    """Stored in Postgres (the insert returns the id and the time)."""
    stored = {"id": 1, "created_at": datetime(2026, 12, 7, 4, 12, 9, tzinfo=timezone.utc)}
    return _client(request, [[stored]]).post(
        "/api/v1/ask/feedback", headers=auth("operator"),
        json={"question": "What is the earthing resistance limit?", "answer": ANSWER, "rating": "up"})


def short_question(request):
    return _client(request).post("/api/v1/ask", headers=auth("engineer"), json={"question": "hi"})


CALLS = {
    ("post", "/api/v1/ask"): [ask, ask_refused],
    ("post", "/api/v1/ask/feedback"): ask_feedback,
    ("get", "/api/v1/documents"): documents,
    ("post", "/api/v1/documents"): [add_document, upload_document],
}
ERRORS = {"403 wrong role": (403, wrong_role), "422 short question": (422, short_question)}
