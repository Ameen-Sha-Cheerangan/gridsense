# Decision record 0019: no vector database (vectors in the service's memory)

**Squad / author:** Knowledge Assistant  
**Status:** accepted

## Context
The knowledge assistant needs a place for its passage vectors and keyword statistics, searched on every question.
Brief 3.3 leaves the vector store free with a written reason. The corpus is 9 PDFs, 69 passages; each passage
vector has 48 numbers (decision records 0011, 0020). Uploaded PDFs must survive a restart (decision record 0010).

## Options considered
1. **A vector database** (Chroma, Qdrant, Weaviate). One more container with its own storage, backups and client,
   built for millions of vectors and approximate search; here it would hold 69 vectors and keep a second copy of
   what Postgres already holds.
2. **pgvector in the shared Postgres.** No new container, but the stack runs the plain `postgres:16` image, so it
   means an extension, a migration and a different image, and BM25 would still be computed in Python.
3. **FAISS in the process.** Fast approximate search, a compiled dependency, for a search that is already
   instant at this size.
4. **NumPy arrays in the process, rebuilt from the documents** (`build_index()` in
   `services/knowledge/app/rag/engine.py`). **Chosen.**

## Decision
- The index (BM25 statistics, the LSA projection and the passage vectors) lives in the knowledge service's memory.
  A search is one matrix product over all passages (exact, not approximate).
- **Postgres is the store of record:** uploaded PDFs are kept in `knowledge_documents`; the shipped ones are in
  `data/raw/documents/`. The index is rebuilt from them at every start and after every upload: parsing the nine
  PDFs takes about 0.6 s and building the index over 69 passages about 10 ms (decision record 0010), so nothing
  needs to persist.
- `/ready` is 200 only once the index is built; `index_version` names it in every answer.

## Consequences
- No extra container, dependency or migration; the whole retrieval path runs in CI with NumPy only.
- One process holds the index. A second replica would see an upload only at its next start (decision record 0010).
- Exact search over every passage grows linearly. Revisit past a few thousand passages, or with several replicas:
  then pgvector in the existing Postgres is the first step, since the documents are already there.
