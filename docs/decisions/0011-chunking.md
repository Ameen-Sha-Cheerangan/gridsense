# Decision record 0011: chunking

**Squad / author:** Knowledge Assistant  
**Status:** accepted

## Context
Brief 8.4 asks for chunking chosen by experiment. The knowledge service cuts documents into one chunk per numbered
clause, capped at 120 words with a 20-word overlap (`CHUNK_WORDS`, `OVERLAP_WORDS` in `app/rag/engine.py`). Those
numbers were never measured.

The corpus decides much of this. The 9 shipped procedures have 69 clauses, of median length 15 words (90th percentile
24, longest 65: GUIDE-01 §3.1). The 120-word cap never cuts anything. The usual alternative is fixed-size windows
that ignore the document's structure.

## Options considered
1. **Clause chunks** (shipped), cap 15, 30, 60 or 120 words, overlap 0, 5 or 10 words (and the shipped 20). A clause
   longer than the cap is cut into overlapping pieces.
2. **Fixed windows**, structure-blind: each document's text cut into 30-, 60- or 120-word windows overlapping by
   0, 10 or 20 words, across clause boundaries.
3. Bigger units (a whole section or document) were not run separately: the 120-word windows already hold most of a
   document (15 windows for 9 documents).

**How it was measured.** `python -m eval.chunking ../../data/raw/documents` (`services/knowledge/eval/chunking.py`)
builds an index per setting and scores it with `run_eval`'s retrieval measures (`retrieval_scores()`) on the 44
answerable questions of `eval/questions.json`: Hit@1, Hit@3, Hit@5 and MRR for hybrid retrieval (BM25 and dense MRR
shown too). The same rule holds for both strategies: **a chunk is a hit only if it holds the whole accepted
clause**, because the answer step needs the rule itself, not part of it. For uncut clause chunks this is exactly
`run_eval`'s rule. "Words read" is the mean length of the five hybrid chunks the answer step sees, which is the cost
side. The run takes about 6 seconds.

## Results
6 December 2026, index `hybrid-bm25-lsa-2` (hand-offs followed). `*` shipped, `>` best (ties are identical indexes).

| | Strategy | Size | Overlap | Chunks | Words / chunk | Words read | Hit@1 | Hit@3 | Hit@5 | **MRR** | BM25 MRR | Dense MRR |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| | clause | 15 | 0 | 105 | 11.0 | 56.2 | 0.386 | 0.409 | 0.409 | 0.394 | 0.398 | 0.371 |
| | clause | 15 | 5 | 110 | 12.4 | 64.2 | 0.386 | 0.409 | 0.409 | 0.398 | 0.398 | 0.375 |
| | clause | 15 | 10 | 128 | 13.7 | 68.9 | 0.409 | 0.409 | 0.409 | 0.409 | 0.398 | 0.383 |
| | clause | 30 | 0 | 71 | 16.3 | 84.9 | 0.773 | 0.909 | 0.955 | 0.846 | 0.854 | 0.808 |
| | clause | 30 | 5 | 71 | 16.5 | 84.0 | 0.773 | 0.932 | 0.955 | 0.852 | 0.854 | 0.821 |
| | clause | 30 | 10 | 71 | 16.6 | 85.4 | 0.773 | 0.909 | 0.955 | 0.850 | 0.854 | 0.812 |
| | clause | 60 | 0 | 70 | 16.6 | 86.6 | 0.773 | 0.909 | 0.955 | 0.848 | 0.854 | 0.811 |
| | clause | 60 | 5 | 70 | 16.6 | 86.3 | 0.773 | 0.909 | 0.955 | 0.848 | 0.854 | 0.811 |
| | clause | 60 | 10 | 70 | 16.7 | 86.0 | 0.773 | 0.909 | 0.955 | 0.848 | 0.854 | 0.822 |
| > | clause | 120 | 0, 5 or 10 | 69 | 16.8 | 87.5 | **0.818** | 0.932 | 0.977 | **0.884** | 0.877 | 0.846 |
| >* | clause | 120 | 20 | 69 | 16.8 | 87.5 | **0.818** | 0.932 | 0.977 | **0.884** | 0.877 | 0.846 |
| | window | 30 | 0 | 42 | 27.6 | 139.7 | 0.409 | 0.477 | 0.500 | 0.440 | 0.455 | 0.455 |
| | window | 30 | 10 | 57 | 28.8 | 143.8 | 0.523 | 0.659 | 0.727 | 0.611 | 0.612 | 0.583 |
| | window | 30 | 20 | 102 | 29.6 | 147.9 | 0.591 | 0.773 | 0.795 | 0.694 | 0.613 | 0.685 |
| | window | 60 | 0 | 25 | 46.4 | 249.2 | 0.614 | 0.705 | 0.750 | 0.663 | 0.682 | 0.678 |
| | window | 60 | 10 | 27 | 49.6 | 253.3 | 0.750 | 0.886 | 0.955 | 0.818 | 0.849 | 0.844 |
| | window | 60 | 20 | 29 | 53.8 | 272.3 | 0.682 | 0.932 | 0.955 | 0.796 | 0.825 | 0.831 |
| | window | 120 | 0 | 15 | 77.3 | 431.4 | 0.705 | 0.909 | 0.909 | 0.788 | 0.871 | 0.845 |
| | window | 120 | 10 | 15 | 81.3 | 441.3 | 0.750 | 0.955 | 0.955 | 0.830 | 0.902 | 0.879 |
| | window | 120 | 20 | 15 | 85.3 | 444.2 | 0.795 | 0.977 | **1.000** | 0.869 | 0.945 | 0.934 |

What the table shows:
- **Cutting clauses hurts.** A cap of 30 or 60 cuts only GUIDE-01 §3.1 (65 words). That loses its question (*"What
  should be done when a thermal scan finds a hot connection?"*, no chunk holds the whole clause) and the extra chunk
  pushes *"What should an inspector photograph on arrival?"* from rank 1 to 2: 2 questions, 4.5 points of Hit@1. A
  cap of 15 cuts most clauses and Hit@5 falls to 0.41.
- **Overlap only matters once a clause is cut,** and then by at most one rank on one question (MRR 0.846–0.852 at cap
  30): within noise on 44 questions.
- **Windows find the right region but not the clause.** Overlap matters a lot for windows (30 words: MRR 0.440 →
  0.694 from overlap 0 to 20), since without it a clause falls across a boundary. The 120-word windows reach Hit@5
  1.000 and BM25 MRR 0.945. Fifteen windows for nine documents are close to retrieving whole documents, though: the
  answer step would read 444 words instead of 88, the citation could only say "somewhere in this window", and hybrid
  MRR (0.869) is still below clause chunks (0.884).

## Decision
**Keep clause chunks with a 120-word cap and a 20-word overlap.** The setting ties for the best hybrid MRR and Hit@1.
At caps of 65 words or more no clause in this corpus is cut, so every overlap gives the very same index (69 chunks).
Of the tied settings we keep the shipped one: the cap only matters for an uploaded document with clauses longer than
those shipped, and the settings that do cut clauses (caps 15, 30 and 60) never scored lower with overlap than
without.
The index does not change, so `MODEL_VERSION` stays `hybrid-bm25-lsa-2`. `/model-info` reports the chunk settings.

## Consequences
- Citations stay at clause level ("SOP-03 v1.1 §2.1"), which brief 8.4 asks for, and the answer step reads about 88
  words for five passages, cheap for the language-model answer (A9).
- Each chunk is one rule. A question whose answer spans two clauses needs both retrieved, so `answer()` reads the
  top five, not only the first.
- Revisit if uploaded documents bring long clauses (then rerun `eval.chunking` with the new questions), or if A9's
  answers turn out to need more context than a clause: then try passing each clause's neighbours under the same
  heading to the model while still citing the clause.
- 44 questions over 69 passages: one question moves Hit@1 by 2.3 points. The choice rests on the large effects
  (cutting clauses, windows' cost), not on the small ones.
