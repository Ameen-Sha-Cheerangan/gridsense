-- Knowledge assistant: thumbs up or down on an answer, sent through POST /api/v1/ask/feedback (decision record 0023).
-- Answers themselves are not stored, so each row keeps what was rated: the question, the answer text, its citations,
-- the index version and how the answer was generated. Read when reviewing answers; nothing trains on it.
CREATE TABLE IF NOT EXISTS answer_feedback (
  id BIGSERIAL PRIMARY KEY,
  rating TEXT NOT NULL CHECK (rating IN ('up', 'down')),
  note TEXT,
  question TEXT NOT NULL,
  answer TEXT,                                   -- null for a refusal
  refused BOOLEAN NOT NULL,
  citations JSONB NOT NULL,
  index_version TEXT NOT NULL,
  generation_mode TEXT NOT NULL,                 -- llm, quote or none
  model TEXT,
  prompt_version TEXT,
  username TEXT NOT NULL,                        -- from the token, never from the request body
  created_at TIMESTAMPTZ NOT NULL DEFAULT now());

GRANT SELECT, INSERT ON answer_feedback TO app_rw;
GRANT USAGE, SELECT ON SEQUENCE answer_feedback_id_seq TO app_rw;
