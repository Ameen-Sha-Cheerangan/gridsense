"""The evaluation set and the measures in eval/run_eval.py (no PDFs needed)."""
import pytest

from app.rag.engine import answer, build_index, parse_document
from eval.run_eval import accepted, cited_passages, faithful, is_accepted, load_questions

PAGE = """GridSense Distribution Co.  |  SOP-09  Test Procedure  |  Version 2.0
Test ProcedureDocument SOP-09 | Version 2.0 | Effective 2025-01-01 | Status: Current
1. Inspection
1.1 Inspect every pole-mounted transformer every 6 months.
2. Earthing
2.1 Earthing resistance should be below 5 ohms, measured in dry weather."""


@pytest.fixture
def index():
    doc, ps = parse_document([PAGE], "a")
    return build_index(ps, [doc])


def test_question_set_has_enough_questions_and_a_clean_split():
    qs = load_questions()
    assert len(qs) >= 40
    assert sum(q["doc"] is None for q in qs) >= 8
    assert {q["split"] for q in qs} == {"dev", "heldout"}
    held = [q for q in qs if q["split"] == "heldout"]
    assert any(q["doc"] is None for q in held) and any(q["doc"] for q in held)   # refusal needs both kinds
    texts = [q["q"].strip().lower() for q in qs]
    assert len(texts) == len(set(texts))                                         # no question in both splits
    for q in qs:
        assert (q["doc"] is None) == (q["section"] is None)
        assert q["doc"] is not None or "also" not in q


def test_accepted_sources_include_alternatives_and_chunk_parts():
    item = {"doc": "SOP-01", "section": "6.1", "also": [{"doc": "STD-01", "section": "2.1"}]}
    golds = accepted(item)
    assert is_accepted("STD-01", "2.1", golds)
    assert is_accepted("SOP-01", "6.1 (part 2)", golds)
    assert not is_accepted("SOP-01", "6.2", golds)
    assert accepted({"doc": None, "section": None}) == set()


def test_extractive_answer_is_faithful_to_its_citation(index):
    a = answer(index, "How often should a pole-mounted transformer be inspected?")
    passages = cited_passages(index, a["citations"])
    assert passages and passages[0].section == "1.1"
    assert faithful(a["answer"], passages)


def test_unsupported_or_misattributed_answer_is_not_faithful(index):
    p11, p21 = index.passages
    assert not faithful("According to SOP-09 (version 2.0), section 1.1: Inspect every transformer every "
                        "6 months. Replace the bushings with copper ones every decade.", [p11])
    assert not faithful("According to SOP-09 (version 2.0), section 2.1: Inspect every pole-mounted "
                        "transformer every 6 months.", [p11])                    # names a passage it did not cite
    assert not faithful("Inspect every pole-mounted transformer every 6 months.", [])
    assert faithful("Earthing resistance should be below 5 ohms.", [p21])
