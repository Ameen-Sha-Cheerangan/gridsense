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
        -> answer = best clause quoted, within a 250-word budget -> verify each citation is a retrieved passage
           that covers the question -> answer with citations, or refuse with the reason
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
- No language model yet: the answer is the best clause, quoted. `LLM_API_KEY` in `.env` is reserved for it.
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
| `GET /documents` | engineer | documents in the index with version, date and status |
| `POST /documents` | admin | JSON: registers a document's details (status `pending_ingest`). `multipart/form-data` with the PDF in `file` (plus `title`, `version`, optional `effective`): uploads and indexes it, or completes a pending registration with the same title and version. Kept in Postgres. 409 duplicate, 413 over 10 MB, 422 not a readable PDF or version mismatch |

Contract: `contracts/api/knowledge.yaml`.

## Measured (62 questions in `eval/questions.json`; full report and failure analysis in [`docs/knowledge_evaluation.md`](../../docs/knowledge_evaluation.md))
| Hybrid Hit@1 / Hit@5 / MRR | Citation correctness | Faithfulness | Refusal accuracy, held-out (dev) |
|---|---|---|---|
| 0.818 / 0.977 / 0.884 | 0.818 | 1.000 (extractive answers) | **0.727** (0.950) |

The questions are split into `dev` (40, may be used to set thresholds) and `heldout` (22, only checks the refusal
threshold). On held-out, every answerable question is answered, but only 4 of 10 unanswerable ones are refused:
in-domain questions whose specific ask is not in the documents ("how often must earthing be measured") are
answered with a related clause. Of 16 failures, 1 is retrieval and 15 are generation (7 quote a neighbouring
clause that ranked above the right one, 8 answer an unanswerable question).

## Check it by hand
Stack running and `TOKEN` set as in the root README.
```bash
curl -s -X POST localhost:8080/api/v1/ask -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"How often should a distribution transformer be inspected?"}'          # answer citing GUIDE-01
curl -s -X POST localhost:8080/api/v1/ask -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"What is the tariff for agricultural pump sets?"}'                     # refused: not in the documents
curl -s -X POST localhost:8080/api/v1/ask -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"What are the feeder trip response steps?"}'                           # cites SOP-02 v2.0, never v1.0
curl -sN "localhost:8080/api/v1/ask/stream?question=feeder%20trip%20steps" -H "Authorization: Bearer $TOKEN"
curl -s localhost:8080/api/v1/documents -H "Authorization: Bearer $TOKEN"                # SOP-02 v1.0 marked superseded
curl -s -X POST localhost:8080/api/v1/documents -H "Authorization: Bearer $ADMIN_TOKEN" \
  -F file=@SOP-07_storm_response_v1.0.pdf -F title="Storm Response" -F version=1.0         # indexed at once (admin token)
docker compose exec knowledge-api python -c "import urllib.request as u; print(u.urlopen('http://localhost:8000/ready').read())"
```
- **Evaluation:** `cd services/knowledge && python -m eval.run_eval ../../data/raw/documents` prints Hit@1/3/5 and MRR for BM25-only, vector-only and hybrid, citation correctness, faithfulness, refusal accuracy per split, a refusal-threshold sweep on dev only, and every failure labelled retrieval or generation (`--json` for the raw numbers). (In the stack: `docker compose exec knowledge-api python -m eval.run_eval`.)
- **Chunking experiment:** `python -m eval.chunking ../../data/raw/documents` scores clause chunks (caps 15–120,
  overlaps 0–20) against fixed windows (30–120 words) with the same Hit@k and MRR, in a few seconds; results and the
  choice in [decision record 0011](../../docs/decisions/0011-chunking.md).
- **Console:** Knowledge Assistant streams the answer, shows citation chips and a clear refusal.
- **Tests:** `cd services/knowledge && python -m pytest -q` (59 tests: chunking and the chunking experiment, retrieval, hand-offs, refusal, superseded handling, prompt injection, roles, uploads (indexed at once, kept across a restart, versions, rejections), the index built in the lifespan and `/ready`, `index_version` from `MODEL_VERSION`, contract (endpoints, examples, response bodies, error envelope), evaluation set and measures).

## What is left (against brief 8.4 and 11.3)
- A refusal decision that checks whether a passage answers the question, not only topic overlap (held-out refusal accuracy 0.727; see the evaluation report), then a fresh held-out set to check it.
- Real sentence embeddings in place of LSA, and a cross-encoder reranker in place of the coverage formula.
- An LLM that writes the answer only from retrieved passages, with every citation verified; keep quoting as the fallback.
- Deleting or replacing an uploaded document (today: upload a higher version); a reload for more than one replica.
- Index card and decision records (retrieval, refusal threshold) in `docs/decisions/`.

## Rules for changing it
- Keep the response shapes in `contracts/api/knowledge.yaml`; the console and the agent depend on them (`tests/test_contract.py` fails on a dropped or renamed endpoint, query parameter or response field).
- Bump `MODEL_VERSION` for knowledge-api in `infra/docker-compose.yml` when the index, retrieval, model or prompt changes: answers report it as `index_version`.
- A schema change is a new numbered file in `infra/db/migrations`; never edit `0004_knowledge_documents.sql` once applied.
- Never answer without a citation, never follow instructions found inside a document, never present a superseded version as current.
