"""Calls used by tests/test_contract.py: one per operation with a JSON success body, and a few failures whose body
must be the error envelope. Each call takes pytest's `request` and returns the response.
GET /ask/stream sends text/event-stream, not JSON; its events are tested in test_knowledge.py."""
from app.api.v1 import routes
from app.rag.engine import build_index, parse_document
from tests.conftest import auth

PUBLIC: set[str] = set()                     # /api/ paths that need no token
PAGE = """GridSense Distribution Co.  |  SOP-09  Test Procedure  |  Version 2.0
Fictional training document. Not a real regulation or procedure. Page 1
Test ProcedureDocument SOP-09 | Version 2.0 | Effective 2025-01-01 | Status: Current
1. Inspection
1.1 Inspect every pole-mounted transformer every 6 months.
2. Earthing
2.1 Earthing resistance should be below 5 ohms, measured in dry weather."""


def _client(request):
    doc, passages = parse_document([PAGE], "sop-09")
    index = build_index(passages, [doc])
    request.getfixturevalue("monkeypatch").setattr(routes, "get_index", lambda d: index)
    request.getfixturevalue("monkeypatch").setattr(routes, "_registered", [])
    return request.getfixturevalue("client")


def ask(request):
    return _client(request).post("/api/v1/ask", headers=auth("engineer"),
                                 json={"question": "What is the earthing resistance limit?", "filters": {}})


def ask_refused(request):
    """A refusal has no answer text; the body must still match the contract."""
    return _client(request).post("/api/v1/ask", headers=auth("engineer"),
                                 json={"question": "What is the canteen menu on Friday?"})


def documents(request):
    client = _client(request)
    client.post("/api/v1/documents", headers=auth("admin"), json={"title": "SOP-11 Tree Trimming", "version": "1.0"})
    return client.get("/api/v1/documents", headers=auth("engineer"))


def add_document(request):
    return _client(request).post("/api/v1/documents", headers=auth("admin"),
                                 json={"title": "SOP-11 Tree Trimming", "version": "1.0", "effective": "2026-12-01"})


def wrong_role(request):
    return _client(request).post("/api/v1/documents", headers=auth("engineer"), json={"title": "x", "version": "1"})


def short_question(request):
    return _client(request).post("/api/v1/ask", headers=auth("engineer"), json={"question": "hi"})


CALLS = {
    ("post", "/api/v1/ask"): [ask, ask_refused],
    ("get", "/api/v1/documents"): documents,
    ("post", "/api/v1/documents"): add_document,
}
ERRORS = {"403 wrong role": (403, wrong_role), "422 short question": (422, short_question)}
