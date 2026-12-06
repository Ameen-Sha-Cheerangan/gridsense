# Index card: knowledge assistant

**Name and version:** `hybrid-bm25-lsa-2` (`MODEL_VERSION` in `infra/docker-compose.yml`, reported as every answer's
`index_version` and by `/model-info`). Answer step: prompt `grounded-1` on `gemini:gemini-3.1-flash-lite`.  
**Squad:** Knowledge Assistant  
**Purpose and intended users:** answers for control-room staff and field engineers from the operating procedures,
each claim cited to a clause, or "I cannot find that" when the documents do not hold the answer. Code:
`services/knowledge/app/rag/engine.py` (index, retrieval, gate) and `app/rag/grounded.py` (answer step).

## Data
- **Documents:** the 9 PDFs in `data/raw/documents/` (seven SOP files, two of them versions of SOP-02; one standard; one guide), plus any PDF an admin
  uploads (`POST /documents`, kept in Postgres, decision record 0010). `SOP-02` v1.0 is superseded by v2.0 and is
  filtered out unless a request asks for superseded versions.
- **Passages:** 69, one per numbered clause; median 15 words, 90th percentile 24, longest 65 (decision record 0011).
- The documents are fictional training procedures and the questions were written by the team, so every number
  below describes this corpus only (`data/DATA_CARD.md`).

## Method
- **Chunking:** one chunk per numbered clause, cap 120 words, overlap 20; no clause in this corpus is cut
  (decision record 0011, measured against caps of 15–60 words and fixed windows).
- **Retrieval:** BM25 top 20 and LSA vectors (48 dimensions) top 20, reciprocal rank fusion (k = 60), rerank by
  0.6 × term coverage + 0.4 × vector similarity, hand-off clauses yield to the procedure they name, top 5 kept
  (decision records 0010, 0017).
- **Refusal:** the gate refuses with no model call when no passage holds half the question's terms (or 0.3 of them
  with vector similarity 0.5); then the model says `answerable: false` when the passages are on the topic but do not
  state what was asked (decision records 0012, 0017).
- **Answer check:** every claim must cite passages it was given, contain only numbers found in them, and share 80%
  of its content words with them; a failed claim is dropped with a caveat (decision record 0012).
- **Model down:** the best verified passage is quoted, and the answer says so (decision record 0009).

## Evaluation
`services/knowledge/eval/run_eval.py`, 85 questions: dev 62 (44 answerable, 18 not), held-out 23 (13, 10), written
before the model was run on them. Numbers from `docs/knowledge_evaluation.md` §3, 6 December 2026.

| Retrieval (57 answerable) | Hit@1 | Hit@3 | Hit@5 | MRR |
|---|---|---|---|---|
| BM25 only | 0.789 | 0.930 | 0.982 | 0.867 |
| Dense only (LSA) | 0.772 | 0.947 | 0.982 | 0.861 |
| **Hybrid** | **0.789** | **0.947** | 0.982 | **0.872** |

| Answering | Quote path (baseline) | Model, 4 s timeout |
|---|---|---|
| Citation correctness, first citation | 0.800 | 1.000 |
| Faithfulness (lexical) | 1.000 | 0.965 |
| Refusal accuracy, held-out | 0.609 | 0.826 |
| Refusal accuracy, dev | 0.871 | 0.968 |
| Model latency p50 / p95 | – | 1.0 s / 2.1 s |

The quote-path numbers were rerun for this card with the same result. In the model run, 6 of 70 answers fell back
to quoting (timeouts); every refusal error and wrong first citation came from those fallbacks or from the gate, none
from an answer the model wrote. On 23 held-out questions, treat differences under about 10 points as noise.

## Limits and failure modes
- **The gate refuses two answerable held-out questions** before the model sees them (*"Should a sagging line be
  treated as dead once the breaker is open?"*, *"If load cannot be moved to another feeder, what happens next?"*).
- **When the model is down, the quote path returns:** it quotes rank 1 only (wrong clause in 10 cases) and answers
  in-domain unanswerable questions (7 of 10 held-out).
- **Light stemmer:** "re-energise manually" does not match "manual re-energisation", so one clause is found only at
  rank 10.
- **Faithfulness is lexical:** both flagged model answers were faithful paraphrases, read by hand.
- A false statement in an uploaded document is not detected; uploads are admin-only and audited.
- It must not be used as the source of truth for a procedure: each answer cites the clause to read.

## Operation
- **Versions:** `MODEL_VERSION` for the index (bump when the index or retrieval changes), `PROMPT_VERSION` in
  `grounded.py` for the prompt, `LLM_MODEL` for the model; every answer records all three, and how it was made
  (`generation.mode`: `llm`, `quote` or `none`).
- **Rebuilt** at every start and after every upload (about 10 ms for 69 passages); `/ready` is 200 only when the
  index is in.
- **Rerun** `python -m eval.run_eval ../../data/raw/documents` (no model, as in CI) after any retrieval change, and
  with `--live` after a model or prompt change; compare with the tables above.
- **Roll back** the model by emptying `LLM_API_KEY` (answers quote), the index by reverting the change and the
  version.
