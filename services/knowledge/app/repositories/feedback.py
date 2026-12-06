"""SQL for feedback on answers (table answer_feedback, migration 0005, decision record 0023)."""
import json


def record(conn, *, rating: str, note: str | None, question: str, answer: dict, username: str) -> dict:
    """One row per thumbs up or down; `answer` is the answer as /ask returned it. Returns id and created_at (UTC)."""
    gen = answer["generation"]
    return conn.execute(
        "INSERT INTO answer_feedback (rating, note, question, answer, refused, citations, index_version, "
        "generation_mode, model, prompt_version, username) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, created_at",
        (rating, note, question, answer["answer"], answer["refused"], json.dumps(answer["citations"]),
         answer["index_version"], gen["mode"], gen["model"], gen["prompt_version"], username)).fetchone()
