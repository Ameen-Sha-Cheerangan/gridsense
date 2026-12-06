# Decision record 0010: the knowledge index, uploaded documents and hand-offs

**Squad / author:** Knowledge Assistant  
**Status:** accepted

## Context
Four problems in the knowledge service (plan item A12):
- The index was built on the first question that needed it and cached for the life of the process. `/ready`
  checked only the database, so the service said "ready" before it could answer, and the first question after a
  start was slow.
- `POST /documents` only recorded a document's details, in the process's memory: no file could be uploaded, and a
  restart lost every registration. Brief 8.4 asks for "document versions and updates".
- `index_version` was a constant in `engine.py` (`hybrid-bm25-lsa-1`), separate from `MODEL_VERSION` in
  `infra/docker-compose.yml`. The two could drift apart, and the provenance rule ("bump `MODEL_VERSION` when the
  index changes") then said nothing about what answers report.
- *"What do I do if there is a fallen wire?"* cited SOP-01 §2.2 ("Ask whether anything unsafe is visible, such as
  fallen wires … Any such report is handled under SOP-03") instead of SOP-03, the hazard procedure. The question
  says "wire", SOP-03 says "conductor", so SOP-01's pointer out-scored the procedure it points to.

## Options considered
**Where uploaded files live**
1. Keep memory only. Lost on restart; rejected.
2. Files on a Docker volume, details in Postgres. Two places to back up and keep consistent.
3. **The PDF itself in Postgres** (`BYTEA` in `knowledge_documents`, migration 0004), with its sha256, page and
   passage counts and who registered it. Chosen: the procedures are 2–4 kB each, the database is already backed up
   with the rest of the system, and one row is the whole record. Uploads are capped at 10 MB.

**When the index is built**
1. On the first question (as before). Slow first answer; `/ready` cannot tell.
2. Synchronously in the lifespan handler. The container is not even live until every PDF is read, and a database
   that is late at start would block it.
3. **Started in the lifespan handler, in a background thread** (`Library.start()`): the shipped PDFs first (from
   then on questions are answered), then the uploaded ones from the database, retried every 5 s while it is down.
   `/ready` is 200 only when both are in (`"index": "ok"`); before that it says `building` or `loading_uploads`, and a
   broken shipped PDF gives `failed` instead of a crash. Chosen.

**How an upload reaches the index**
- Parsing PDFs is the slow part (0.6 s for the nine shipped ones on a laptop); `build_index()` over all 69
  passages takes about 10 ms. So each document is parsed once, and on upload the index is rebuilt whole and swapped in. Requests
  in flight keep the old index. No incremental index structure is needed at this corpus size.
- The document's own "Document SOP-11 | Version 1.0 | … | Status: Current" line gives its id and status; an upload
  whose stated version differs from the form's is refused (422). A PDF without that line gets the id `DOC-<n>` and
  status current. A PDF without numbered clauses is split page by page, so any text PDF is searchable.
- When two versions of one document are both current, the higher one stays current and the other is treated as
  superseded (`resolve_versions()`), so uploading SOP-02 v3.0 retires v2.0 from answers without editing a file.

**The fallen-wire question**
1. A synonym list (wire ↔ conductor). Fixes this question only, and every new document needs new entries.
2. Wait for real embeddings and a cross-encoder (A10) or the language-model answer (A9).
3. **Follow hand-offs.** A clause whose wording hands the case over ("handled under SOP-03", "follow SOP-03", "see",
   "refer to", "covered by") is a pointer, not the answer. When one is retrieved, the referenced document's best
   clauses for the question (up to two, each sharing at least one question term, within the request's filters) are
   placed just ahead of it; the hand-off clause stays in the list. A plain mention ("stricter than … STD-01") is not
   a hand-off. Chosen: it is about the corpus's structure rather than one question, and it keeps the safety
   procedure in front of the user for every hazard question that lands on an intake clause.

## Decision
Options 3, 3, the rebuild-and-swap upload path, and hand-off following. `index_version` is now `MODEL_VERSION`
(`hybrid-bm25-lsa-2`: the retrieval changed), and `/model-info` shows the same value with the index's state,
document and passage counts, and chunk settings. Registrations and uploads write an `audit_log` row.

**Measured** (`python -m eval.run_eval`, the 44 answerable questions, with and without hand-off following):

| Hybrid retrieval | Hit@1 | Hit@3 | Hit@5 | MRR | Citation correctness |
|---|---|---|---|---|---|
| Without hand-offs | 0.818 | 0.932 | 0.977 | 0.888 | 0.818 |
| **With hand-offs** | **0.818** | 0.932 | 0.977 | 0.884 | 0.818 |

The rule fixes *"What do I do if there is a fallen wire?"* (now SOP-03 §1.1, then §2.1, then the SOP-01 hand-off)
and costs one question added on purpose to measure it: *"What should we ask a caller about safety at intake?"*,
whose answer **is** the hand-off clause (SOP-01 §2.2, now cited third, after SOP-03 §2.1). Same Hit@1, different
error: we prefer the one that shows an engineer the hazard procedure. The other hand-off in the corpus (SOP-02 §2.2,
"do not re-energise and follow SOP-03") now leads to SOP-03 §4.1, which is also an accepted answer. Refusal accuracy
is unchanged (held-out 0.727, dev 0.950).

## Consequences
- A restart keeps registrations and uploads; a new PDF is answerable as soon as `POST /documents` returns, with no
  image rebuild. Tested in `tests/test_documents.py` (upload, restart, supersede, rejections, `/ready`, version).
- One process holds the index. With two replicas, an upload reaches the other one only at its next start; a
  periodic reload from `knowledge_documents` would fix that if the service is ever scaled out.
- There is no delete or replace endpoint: a wrong upload is retired by uploading a higher version, or removed from
  the table by an administrator followed by a restart.
- A false statement in an uploaded document is not detected (it is not an injection). Only an admin can upload,
  each upload is in `audit_log` with its sha256, and the citation shows which document an answer came from.
- Hand-off following is lexical. A question answered by the hand-off clause itself ranks it lower; the
  language-model answer step (A9), which reads all retrieved passages, is the planned fix for that case.
- Revisit when the corpus grows past a few thousand passages (rebuild-and-swap time) or gains documents that use
  other referral wording.
