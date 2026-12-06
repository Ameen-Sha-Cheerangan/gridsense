"""B9: POST /ask/feedback stores a thumbs up or down with the answer it rates (decision record 0023)."""
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import auth
from tests.contract_calls import ANSWER

URL = "/api/v1/ask/feedback"
STORED = {"id": 7, "created_at": datetime(2026, 12, 7, 9, 42, 9, tzinfo=timezone(timedelta(hours=5, minutes=30)))}


def body(**over):
    b = {"question": "What is the earthing resistance limit?", "answer": copy.deepcopy(ANSWER), "rating": "down",
         "note": "  Should say how often to measure it.  "}
    b.update(over)
    return b


@pytest.fixture
def params(conn):
    """The parameters of every query the route runs, in order."""
    seen, run = [], conn.execute

    def execute(sql, p=None):
        seen.append(p)
        return run(sql, p)
    conn.execute = execute
    return seen


def test_feedback_is_stored_with_the_answer_the_user_and_utc_time(client, conn, params):
    conn.rows = [[STORED]]
    r = client.post(URL, headers=auth("engineer", user="eng-1"), json=body(username="someone-else"))
    assert r.status_code == 201
    assert r.json() == {"feedback_id": 7, "status": "recorded", "created_at": "2026-12-07T04:12:09Z"}
    assert "INSERT INTO answer_feedback" in conn.sql[0]
    (rating, note, question, answer, refused, citations, index_version, mode, model, prompt, user), = params
    assert (rating, note, question, answer, refused) == (
        "down", "Should say how often to measure it.", "What is the earthing resistance limit?", ANSWER["answer"],
        False)
    assert json.loads(citations) == ANSWER["citations"]
    assert (index_version, mode, model, prompt) == ("dev", "quote", None, None)
    assert user == "eng-1"                                          # from the token, never from the body


def test_a_refusal_and_a_model_answer_can_be_rated_and_the_note_is_optional(client, conn, params):
    refused = {**ANSWER, "answer": None, "refused": True, "reason": "not covered", "citations": [],
               "generation": {"mode": "llm", "model": "gemini:x", "prompt_version": "grounded-1", "fallback": None,
                              "unsupported_claims": 0}}
    conn.rows = [[STORED]]
    r = client.post(URL, headers=auth("operator"), json=body(answer=refused, rating="up", note="   "))
    assert r.status_code == 201
    rating, note, _, answer, was_refused, citations, _, mode, model, prompt, _ = params[0]
    assert (rating, note, answer, was_refused, citations) == ("up", None, None, True, "[]")
    assert (mode, model, prompt) == ("llm", "gemini:x", "grounded-1")


@pytest.mark.parametrize("change", [
    {"rating": "sideways"},
    {"rating": None},
    {"note": "x" * 501},
    {"question": "hi"},
    {"answer": None},
    {"answer": {"answer": "text only"}},                              # not an answer from /ask
])
def test_invalid_feedback_is_422_and_nothing_is_stored(client, conn, change):
    r = client.post(URL, headers=auth("operator"), json=body(**change))
    assert r.status_code == 422 and r.json()["code"] == "validation_error"
    assert conn.sql == []


def test_without_a_token_401_and_with_another_role_403(client, conn):
    assert client.post(URL, json=body()).status_code == 401
    r = client.post(URL, headers=auth("planner"), json=body())
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert conn.sql == []
