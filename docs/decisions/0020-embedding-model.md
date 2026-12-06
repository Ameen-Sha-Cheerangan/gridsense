# Decision record 0020: the embedding model (LSA for now)

**Squad / author:** Knowledge Assistant  
**Status:** accepted

## Context
Brief 3.3 leaves the models free with a written reason. The language model is chosen in decision record 0009 (hosted
Gemini `gemini-3.1-flash-lite`, also used by the agent, decision record 0013); the anomaly and forecast models are
chosen in their own areas. This record covers the one model left: the passage embeddings that give the
knowledge assistant its "dense" retrieval next to BM25 (decision record 0017).

## Options considered
1. **A sentence-embedding model** (for example a small open model run on CPU). Better at related wording than word
   counts, but it needs PyTorch or an ONNX runtime and the model's weights in the knowledge image, and it was not
   built or measured here.
2. **A hosted embedding API.** No weights in the image, but every question and every rebuild would call the
   provider, on the same free-tier quota as the answers (decision record 0009), and retrieval would stop when the
   provider is down.
3. **LSA: TF-IDF and a truncated SVD to 48 dimensions, NumPy only** (`build_index()`,
   `services/knowledge/app/rag/engine.py`). Trained on the corpus itself at every build, in about 10 ms.
   **Chosen.**

## Decision
LSA, as a stand-in that keeps the whole retrieval path offline and fast. Its place in the code is the index's
`vector()` and the SVD in `build_index()`, so a sentence-embedding model can replace it without changing the
rest of the pipeline.

**Measured** (`python -m eval.run_eval ../../data/raw/documents`, 57 answerable questions,
`docs/knowledge_evaluation.md` §3): dense only (LSA) MRR 0.861, BM25 only 0.867, hybrid 0.872; Hit@5 0.982 for all
three. On this corpus LSA adds little on its own, and the hybrid is what the service uses.

## Consequences
- Retrieval works with no key, no download and no network, in CI and on a fresh clone.
- LSA only links words that occur together in these 69 passages; it does not know synonyms ("wire" against
  "conductor" needed the hand-off rule, decision record 0010), and the light stemmer misses some word forms
  (`docs/knowledge_evaluation.md` §4.1).
- Revisit with plan item A10: add a sentence-embedding model as a row of the retrieval table, and keep it only if it
  beats the hybrid on the dev questions.
