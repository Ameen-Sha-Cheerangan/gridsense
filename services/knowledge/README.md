# services/knowledge: Knowledge squad

**Concept:** GenAI and retrieval-augmented generation  
**Brief section:** 8.4

## Mission
Give engineers fast answers from procedures and standards, with the exact source, and refuse when the evidence is not there.

## Data you use
`data/raw/documents/*.pdf`. Real public documents may be added after checking they may be used.

## Endpoints you must expose
(Starter specification: `contracts/api/knowledge.yaml`. Every service also exposes `/health`, `/ready` and `/model-info`.)
- `POST /api/v1/ask`, `GET /api/v1/ask/stream`
- `GET /api/v1/documents`, `POST /api/v1/documents`

## What you build
- Ingestion: parsing with checks, structure-aware chunking, metadata, index
- Retrieval design with a measured justification
- Cited answers and a designed refusal behaviour; handling of document versions
- Evaluation harness: your own question set of at least 40, with unanswerable questions
- Knowledge Assistant panel with streaming and citations in `console/src/features/knowledge/`

## Your choices (justify each in a decision record)
Embedding and language models, index, chunking, retrieval and reranking approach.

## What you must not do
- Answer without a citation
- Follow instructions found inside a document
- Present a superseded version as current

## Standards that apply
Section 6 (FastAPI) and Section 7 (React) of the brief. Definition of done: Section 9.3. Evaluation criteria: Section 11.

## Suggested layout
```
services/knowledge/
  app/ (main.py, api/v1/, schemas/, services/, repositories/, core/)
  tests/
  Dockerfile
  pyproject.toml
  README.md   (replace this file with your own once you start)
```


## Current state (updated 5 December 2026)
**Area:** GenAI and RAG. **Data:** the 9 PDFs in `data/raw/documents/`.
`SOP-02_feeder_trip_response_v1.0_SUPERSEDED.pdf` is never presented as current; v2.0 is.

**What already runs:** PDF parsing into numbered clauses with metadata (document, version, section, page, effective
date); BM25 keyword search and LSA vectors fused by reciprocal rank, then reranked; answers quote the best clauses
with citations that are checked against the retrieved text; refusal when the evidence is weak; superseded
versions skipped unless asked for; `/ask/stream` sends server-sent events. A 34-question evaluation set lives in
`eval/`.

**Measured:** right source first for 79% of answerable questions, MRR 0.87; all 6 out-of-scope questions refused
(the threshold was tuned on the same set, so this is optimistic).

**Next:** real embeddings in place of LSA; an LLM that writes the answer from retrieved passages only, with each
citation verified; grow the question set to 40+, including unanswerable ones; the hazard query should cite SOP-03.

### Working on it
- Branch: `<yourname>-<feature>` (one person, one branch), pull request into `main`; CI must pass.
- Run only your service's tests: `cd services/knowledge && python -m pytest -q`. Run the whole stack:
  `docker compose up -d --build`, then `docker compose run --rm pipeline` once to load the data.
- Keep the response shapes in `contracts/api/knowledge.yaml`; `tests/test_contract.py` fails if they drift. Need a change?
  Agree it with Platform and the console first.
- Bump `MODEL_VERSION` in `infra/docker-compose.yml` when the model, index or prompt changes.
- Write your choices down in `docs/decisions/` (template in `docs/templates/`), plus a model card for a model.
