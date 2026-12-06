import pytest

from app.rag.engine import answer, build_index, chunk, parse_document, rrf
from tests.conftest import auth

PAGE = """GridSense Distribution Co.  |  SOP-09  Test Procedure  |  Version 2.0
Fictional training document. Not a real regulation or procedure. Page 1
Test ProcedureDocument SOP-09 | Version 2.0 | Effective 2025-01-01 | Status: Current
1. Inspection
1.1 Inspect every pole-mounted transformer every 6 months.
2. Earthing
2.1 Earthing resistance should be below 5 ohms,
measured in dry weather.
3. Crews
3.1 A crew must reach a reported hazard within 45 minutes in towns."""
OLD = PAGE.replace("Version 2.0", "Version 1.0").replace("Current", "Superseded").replace("6 months", "12 months")
OTHER = PAGE.replace("SOP-09", "SOP-10").replace("Test Procedure", "Billing Rules").replace(
    "1.1 Inspect every pole-mounted transformer every 6 months.", "1.1 Billing complaints are resolved in 15 working days.")


@pytest.fixture
def index():
    docs, ps = [], []
    for page, fid in ((PAGE, "a"), (OLD, "b"), (OTHER, "c")):
        d, p = parse_document([page], fid)
        docs.append(d)
        ps += p
    return build_index(ps, docs)


def test_parse_reads_metadata_and_clauses(index):
    assert index.docs[0] == {"doc_id": "SOP-09", "title": "Test Procedure", "version": "2.0",
                             "effective": "2025-01-01", "status": "current"}
    assert [p.section for p in index.passages[:3]] == ["1.1", "2.1", "3.1"]
    assert "dry weather" in index.passages[1].text          # wrapped line joined to its clause


def test_chunk_caps_size_with_overlap():
    parts = chunk(" ".join(str(i) for i in range(300)), cap=120, overlap=20)
    assert len(parts) == 3 and parts[1].split()[0] == "100"


def test_rrf_rewards_agreement():
    fused = rrf([[1, 2, 3], [2, 1, 4]])
    assert fused[1] == fused[2] > fused[3] > 0


def test_answer_cites_current_version_only(index):
    a = answer(index, "How often is a pole-mounted transformer inspected?")
    assert not a["refused"] and "6 months" in a["answer"]
    assert all(c["document"] == "SOP-09 v2.0" and c["verified"] for c in a["citations"])


def test_superseded_version_on_request(index):
    a = answer(index, "How often is a pole-mounted transformer inspected?",
               {"include_superseded": True, "doc_ids": ["SOP-09"]})
    assert {c["document"] for c in a["citations"]} <= {"SOP-09 v2.0", "SOP-09 v1.0"}


def test_doc_filter(index):
    a = answer(index, "billing complaints resolved", {"doc_ids": ["SOP-09"]})
    assert a["refused"] or all(c["document"].startswith("SOP-09") for c in a["citations"])


def test_refuses_when_not_in_documents(index):
    a = answer(index, "What is the price of copper cable?")
    assert a["refused"] and a["citations"] == []


def test_ask_endpoint(client, use_index, index):
    use_index(index)
    r = client.post("/api/v1/ask", json={"question": "earthing resistance limit"}, headers=auth("engineer"))
    assert r.status_code == 200 and r.json()["citations"][0]["section"] == "2.1"


def test_stream_sends_events(client, use_index, index):
    use_index(index)
    r = client.get("/api/v1/ask/stream", params={"question": "earthing resistance"}, headers=auth())
    assert "event: citations" in r.text and r.text.rstrip().endswith('{"refused": false}')


def test_only_admin_registers_documents(client, conn):
    body = {"title": "New SOP", "version": "1.0"}
    conn.rows = [[], [{"doc_id": "DOC-001", "id": 1, "title": "New SOP", "version": "1.0", "effective": None,
                       "status": "pending_ingest", "has_file": False}]]        # find: none; insert returns the row
    assert client.post("/api/v1/documents", json=body, headers=auth("engineer")).status_code == 403
    assert client.post("/api/v1/documents", json=body, headers=auth("admin")).status_code == 201
