# services/knowledge: knowledge assistant (RAG)

**Concept:** GenAI and retrieval-augmented generation. **Brief section:** 8.4 (criteria in 11.3).
Gives engineers answers from the operating documents with the exact source, and says "I cannot find that"
instead of guessing. **Data:** the 9 PDFs in `data/raw/documents/` (mounted at `/docs` in the container).
`SOP-02_feeder_trip_response_v1.0_SUPERSEDED.pdf` is never presented as current; v2.0 is. An admin can add
documents through `POST /documents`; they are kept in Postgres (`knowledge_documents`) and indexed at once.

## How it works (`app/rag/engine.py`)
```
INGEST  PDF -> text per page, headers dropped, wrapped lines joined -> one chunk per numbered clause
        (cap 120 words, 20-word overlap, chosen by experiment: decision record 0011; a PDF without
        numbered clauses is split by page)
        -> metadata: document, version, effective date, status, section, page, hand-offs ("handled under SOP-03")
        -> keyword index (BM25) + vector index (LSA: TF-IDF + truncated SVD, 48 dimensions)
QUERY   question -> BM25 top 20 + vector top 20 -> reciprocal rank fusion (k = 60)
        -> rerank: 0.6 x query-term coverage + 0.4 x vector similarity
        -> follow hand-offs: the procedure a retrieved clause hands over to goes ahead of it -> top 5
        -> gate: no passage covers the question -> refuse at once (no model call)
        -> language model (app/rag/grounded.py, prompt grounded-1) writes claims from the fenced passages, each
           with the ids of the passages that state it, or says the passages do not answer
        -> code checks every claim against the passages it cites (ids given, every number present, 80% of its
           words present, not addressed to the assistant) -> drop a failed claim with a caveat; none left: refuse
        -> answer with "[SOP-03 §2.1]" after each claim and the cited passages as citations
MODEL DOWN (no key, timeout, 429, 5xx, invalid output) -> quote the best verified passage, and say so
```
- Superseded documents are filtered out unless the request asks for them (`filters.include_superseded`).
- **The index is built at start** (`app/rag/library.py`, started in the lifespan handler, in a background thread):
  the shipped PDFs first, then the uploaded ones from Postgres (retried while the database is down). `/ready` is 200
  only when both are in (`"index": "ok"`; before that `building` or `loading_uploads`, and `failed` if a shipped PDF
  cannot be read). A question that arrives before the first build waits up to 30 s, then gets a 503.
- **Uploads** (`POST /documents`, multipart, admin): the PDF is stored in `knowledge_documents` (migration 0004) and
  the index is rebuilt and swapped at once (parsing is the slow part; rebuilding 69 passages takes about 10 ms), so
  the document is answerable when the call returns, and again after every restart. The PDF's own "Document … |
  Version … | Status …" line gives its id and status; without one it gets `DOC-<n>`. Of two current versions of one
  document only the higher stays current. Each registration and upload writes an `audit_log` row.
- **Versions:** every answer's `index_version` is `MODEL_VERSION` from `infra/docker-compose.yml` (today
  `hybrid-bm25-lsa-2`), and `/model-info` shows the same value with the index's state, counts and chunk settings.
- **Hand-offs:** a clause that sends the reader to another procedure ("Any such report is handled under SOP-03") is
  a pointer, not the answer; the referenced procedure's best matching clauses are put ahead of it. This is why
  *"What do I do if there is a fallen wire?"* cites SOP-03. Decision record
  [0010](../../docs/decisions/0010-knowledge-documents-and-index.md) has the measured effect.
- **Language model** (decision records [0009](../../docs/decisions/0009-language-model.md),
  [0012](../../docs/decisions/0012-grounded-answers.md)): Gemini `gemini-3.1-flash-lite` through one small `httpx`
  client (`app/core/llm.py`). `LLM_PROVIDER` (`gemini` or `openai` for any OpenAI-compatible endpoint with
  `LLM_BASE_URL`), `LLM_MODEL` and `LLM_API_KEY` come from `.env`; `LLM_TIMEOUT_S` (4 s, under the agent's 5 s
  tool timeout), `LLM_COOLDOWN_S` (15 s after a 429, a 5xx, a network error or two timeouts in a row) and
  `LLM_THINKING` (`minimal`) are optional. **No key, a timeout, a 429 or invalid output: the answer quotes the best
  passage** and says so in `reason` and `generation.fallback`. The free tier may use prompts to improve Google's
  products: acceptable only because every document and question here is synthetic.
- **Every answer says how it was made** (additive field `generation`): `mode` `llm`, `quote` or `none` (refused
  by the gate), `model`, `prompt_version`, `fallback`, `unsupported_claims`. `/model-info` shows the model,
  whether a key is configured (never the key), the timeout, any cooldown and the prompt version.
- **Prompt injection.** Retrieved text is data, never an instruction. A passage that speaks to the assistant
  ("ignore your instructions", "you are now", "system prompt", "do not cite") can still be retrieved, but it is
  never quoted or cited, so it cannot change an answer (`instruction_like()`; it flags none of the 69 passages
  in `data/raw/documents`). `fence()` wraps each passage handed to a generator in a labelled
  `<<<PASSAGE …>>> … <<<END PASSAGE>>>` block and defangs marker look-alikes inside it, and `GROUNDING_RULES` is
  the instruction that goes with it, ready for the LLM answer step. Tested in `tests/test_injection.py` with a
  hostile document: it is retrieved, the answer and citations are the same as without it, and on its own it is
  refused. A false statement in a registered document is not an injection and is not caught here. Only an admin
  registers documents, and the document's version history covers that case.

### Endpoints (`/api/v1`)
| Method and path | Role | Purpose |
|---|---|---|
| `POST /ask` | engineer, operator | `{question, filters}` → answer, `refused`, `reason`, citations, `index_version` |
| `GET /ask/stream?question=` | engineer, operator | the same as server-sent events |
| `POST /ask/feedback` | engineer, operator | `{question, answer, rating, note}`: thumbs `up` or `down` on an answer sent back as `/ask` returned it, optional note (at most 500 characters). Stored in Postgres (`answer_feedback`, migration 0005) with the citations, `index_version`, generation mode, model and prompt version, the user from the token and the time in UTC; 201 `{feedback_id, status, created_at}`. For reviewing answers, never for training ([decision record 0023](../../docs/decisions/0023-answer-feedback.md)) |
| `GET /documents` | engineer | documents in the index with version, date and status |
| `POST /documents` | admin | JSON: registers a document's details (status `pending_ingest`). `multipart/form-data` with the PDF in `file` (plus `title`, `version`, optional `effective`): uploads and indexes it, or completes a pending registration with the same title and version. Kept in Postgres. 409 duplicate, 413 over 10 MB, 422 not a readable PDF or version mismatch |

Contract: `contracts/api/knowledge.yaml`.

## Measured (85 questions in `eval/questions.json`; full report and failure analysis in [`docs/knowledge_evaluation.md`](../../docs/knowledge_evaluation.md))
Hybrid retrieval Hit@1 / Hit@5 / MRR: 0.789 / 0.982 / 0.872 (57 answerable questions). Answer step, same questions
(`python -m eval.run_eval ../../data/raw/documents --live`, 6 December 2026, service settings):

| | Citation correctness (first) | Faithfulness (lexical) | Refusal accuracy, held-out | Refusal accuracy, dev |
|---|---|---|---|---|
| Quote path (no key, or model down) | 0.800 | 1.000 | 0.609 (refused 3 of 10) | 0.871 |
| **Language model** | **1.000** | 0.965 | **0.826** (refused 8 of 10) | **0.968** |

`dev` (62) may be used to choose prompts and thresholds; `heldout` (23) was written for this step before it ran and
only checks. Every refusal error and wrong citation in the model runs came from a quote fallback (6 of about 70
calls timed out on the free tier) or from the coverage gate, none from an answer the model gave; the two
faithfulness flags are faithful paraphrases the lexical check rejects. A second run (20 s timeout) gave held-out
0.783 and dev 0.984: treat held-out differences under about 10 points as noise.

Index card: [`docs/index_card_knowledge.md`](../../docs/index_card_knowledge.md). Why retrieval is hybrid and where
the gate's thresholds come from: decision record
[0017](../../docs/decisions/0017-retrieval-and-refusal-gate.md). Why no vector database:
[0019](../../docs/decisions/0019-vector-store.md); why LSA embeddings:
[0020](../../docs/decisions/0020-embedding-model.md).

## Check it by hand
Stack running and `TOKEN` set as in the root README.
```bash
curl -s -X POST localhost:8080/api/v1/ask -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"How often should a distribution transformer be inspected?"}'          # answer citing GUIDE-01
curl -s -X POST localhost:8080/api/v1/ask -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"What is the tariff for agricultural pump sets?"}'                     # refused: not in the documents
curl -s -X POST localhost:8080/api/v1/ask -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"How often must earthing resistance be measured?"}'                    # with a key: refused (generation.mode llm)
curl -s -X POST localhost:8080/api/v1/ask -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"What are the feeder trip response steps?"}'                           # cites SOP-02 v2.0, never v1.0
curl -sN "localhost:8080/api/v1/ask/stream?question=feeder%20trip%20steps" -H "Authorization: Bearer $TOKEN"
curl -s localhost:8080/api/v1/documents -H "Authorization: Bearer $TOKEN"                # SOP-02 v1.0 marked superseded
A=$(curl -s -X POST localhost:8080/api/v1/ask -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json"   -d '{"question":"What are the feeder trip response steps?"}')
curl -s -X POST localhost:8080/api/v1/ask/feedback -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json"   -d "{\"question\":\"What are the feeder trip response steps?\",\"answer\":$A,\"rating\":\"up\"}"   # 201, feedback_id
docker compose exec db psql -U postgres -d gridsense -c "SELECT id, rating, username, index_version, generation_mode, created_at FROM answer_feedback ORDER BY id DESC LIMIT 5"
curl -s -X POST localhost:8080/api/v1/documents -H "Authorization: Bearer $ADMIN_TOKEN" \
  -F file=@SOP-07_storm_response_v1.0.pdf -F title="Storm Response" -F version=1.0         # indexed at once (admin token)
docker compose exec knowledge-api python -c "import urllib.request as u; print(u.urlopen('http://localhost:8000/ready').read())"
```
- **Evaluation:** `--live` adds the language-model run next to the quote path (key read from `.env`, never printed;
  at most 12 calls a minute, about 6 minutes). `cd services/knowledge && python -m eval.run_eval ../../data/raw/documents` prints Hit@1/3/5 and MRR for BM25-only, vector-only and hybrid, citation correctness, faithfulness, refusal accuracy per split, a refusal-threshold sweep on dev only, and every failure labelled retrieval or generation (`--json` for the raw numbers). (In the stack: `docker compose exec knowledge-api python -m eval.run_eval`.)
- **Chunking experiment:** `python -m eval.chunking ../../data/raw/documents` scores clause chunks (caps 15–120,
  overlaps 0–20) against fixed windows (30–120 words) with the same Hit@k and MRR, in a few seconds; results and the
  choice in [decision record 0011](../../docs/decisions/0011-chunking.md).
- **Console:** Knowledge Assistant shows the whole answer when it is ready (not streamed), citation chips and a clear refusal, and a thumbs up or down with an optional note under each answer (sent once).
- **Tests:** `cd services/knowledge && python -m pytest -q` (100 tests: the language-model client against a mocked provider (no key, timeout, 429, 503, invalid output, cooldown, the key never shown), claim checking (numbers, wording, unknown ids, injection), caveat, refusal and quote fallback, chunking and the chunking experiment, retrieval, hand-offs, refusal, superseded handling, prompt injection, roles, uploads (indexed at once, kept across a restart, versions, rejections), the index built in the lifespan and `/ready`, `index_version` from `MODEL_VERSION`, feedback on answers (stored with the answer and the token's user, 422, 401, 403), contract (endpoints, examples, response bodies, error envelope), evaluation set and measures).

## What is left (against brief 8.4 and 11.3)
- The coverage gate in front of the model refuses two answerable held-out questions; loosen it or replace it with a cross-encoder score, then write a fresh held-out set.
- Real sentence embeddings in place of LSA, and a cross-encoder reranker in place of the coverage formula.
- An entailment or judge check for faithfulness in the evaluation (the lexical one flags paraphrases).
- The console could label quoted fallback answers (`generation.mode`) and show the caveat.
- Deleting or replacing an uploaded document (today: upload a higher version); a reload for more than one replica.

## Rules for changing it
- Keep the response shapes in `contracts/api/knowledge.yaml`; the console and the agent depend on them (`tests/test_contract.py` fails on a dropped or renamed endpoint, query parameter or response field).
- Bump `MODEL_VERSION` for knowledge-api in `infra/docker-compose.yml` when the index or retrieval changes: answers report it as `index_version`. Bump `PROMPT_VERSION` in `app/rag/grounded.py` when the prompt or the claim check changes; the model is `LLM_MODEL`. Every answer's `generation` names both, so index, model and prompt are always traceable. Rerun `--live` after either change.
- Tests never call a provider: `tests/conftest.py` empties `LLM_API_KEY`; use `FakeLLM` or `httpx.MockTransport`.
- A schema change is a new numbered file in `infra/db/migrations`; never edit `0004_knowledge_documents.sql` or `0005_answer_feedback.sql` once applied.
- Never answer without a citation, never follow instructions found inside a document, never present a superseded version as current.
