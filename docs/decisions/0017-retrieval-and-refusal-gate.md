# Decision record 0017: hybrid retrieval and the refusal gate

**Squad / author:** Knowledge Assistant  
**Status:** accepted

## Context
Records 0010–0012 cover the index's life cycle and hand-offs, the chunking and the grounded answer step. None says
why retrieval is hybrid, or where the gate that refuses before any model call gets its thresholds. Both are in
`services/knowledge/app/rag/engine.py`:
- `retrieve()`: BM25 top 20 (`k1` 1.5, `b` 0.75) and LSA vector top 20 (TF-IDF and truncated SVD, 48 dimensions),
  fused by reciprocal rank fusion (`RRF_K` = 60), reranked by `0.6 × query-term coverage + 0.4 × vector similarity`,
  hand-offs followed (0010), top 5 kept.
- `verify()`: a passage supports the question when it holds at least half the question's terms
  (`min_coverage` 0.5), or when its vector similarity is at least 0.5 and it holds at least 0.3 of the terms. When no
  passage passes, the question is refused with no model call (0012).

Brief 8.4 asks for retrieval and a refusal threshold chosen by measurement.

## Options considered
**Retrieval** (`python -m eval.run_eval ../../data/raw/documents`, 57 answerable questions, top 10 per method;
`docs/knowledge_evaluation.md` §3):

| Method | Hit@1 | Hit@3 | Hit@5 | MRR |
|---|---|---|---|---|
| BM25 only | 0.789 | 0.930 | 0.982 | 0.867 |
| Dense only (LSA) | 0.772 | 0.947 | 0.982 | 0.861 |
| **Hybrid** (RRF, rerank, hand-offs) | **0.789** | **0.947** | 0.982 | **0.872** |

A cross-encoder reranker and sentence embeddings (plan item A10) were not built, so they are not in the table.

**Refusal gate.**
1. **Thresholds on term coverage and vector similarity**, chosen on dev. `run_eval` sweeps 45 combinations on the
   62 dev questions with the quote path. Best: coverage 0.6, similarity 0.6, refusal accuracy 0.887. The shipped
   0.5 / 0.5 / 0.3 gives 0.871.
2. **No gate: let the model decide every refusal.** The model declined every unanswerable question that reached it
   (0012), but every far-off question would then cost a model call and open a prompt to it.
3. **A cross-encoder score as the gate** (A10). Not built.

## Decision
- **Hybrid retrieval.** On this corpus it ties BM25 at rank 1 and gains at rank 3 and in MRR. The margin is
  small (MRR 0.872 against 0.867; one question moves Hit@1 by 1.8 points), so the reason is robustness more than
  the number: BM25 rewards the question's exact words, the vectors related wording, and fusing ranks needs no
  calibration between their scores. Hit@5 is 0.982 for all three, which is what the
  answer step needs (it reads the top five).
- **RRF k = 60 and the 0.6 / 0.4 rerank are not tuned.** 60 is the value from the paper that introduced RRF; the
  rerank weights favour the question's own terms because procedures are worded precisely. Neither was swept.
- **Keep the gate at 0.5 / 0.5 / 0.3.** Since the model makes the refusal decision (0012), the gate only has to stop
  far-off questions cheaply. The dev sweep's best (0.887) is 1.6 points over the shipped setting on 62 questions,
  within noise, and that setting is stricter (coverage 0.6), while the shipped gate already refuses two
  answerable held-out questions before the model sees them (0012).

## Consequences
- No threshold on these two signals separates in-domain unanswerable questions from answerable ones: answerable
  questions go as low as coverage 0.33 and similarity 0.57, unanswerable ones as high as 0.67 and 0.93
  (`docs/knowledge_evaluation.md` §4.3). Without the model, the quote path answers 7 of 10 held-out unanswerable
  questions (refusal accuracy 0.609).
- The light stemmer misses word forms ("re-energise manually" against "manual re-energisation"), so one question
  finds its clause only at rank 10 (§4.1).
- Revisit with A10: add sentence embeddings and a cross-encoder as rows of the retrieval table, try the
  cross-encoder score as the gate, then move the held-out questions to dev and write a fresh set.
