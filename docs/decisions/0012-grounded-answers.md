# Decision record 0012: grounded answers and claim checking

**Squad / author:** Knowledge Assistant  
**Status:** accepted

## Context
Until now the knowledge service quoted the single best clause (decision record 0010 has the retrieval side). The
evaluation (`docs/knowledge_evaluation.md`) showed what that cannot fix:
- **Wrong clause quoted.** The right clause was often retrieved at rank 2–5 while a neighbouring one was quoted.
- **In-domain questions answered.** Questions whose topic is in the documents but whose specific ask is not
  (*"How often must earthing resistance be measured?"*) were answered with a related clause, because the refusal
  gate measures topic overlap. No threshold separated them.

Brief 8.4 asks for answers that cite each claim, verified, with a refusal when the documents do not hold the
answer. Decision record 0009 chose the model and the client.

## Options considered
1. **Free text with citations in brackets**, checked afterwards by parsing. Fragile: the model decides the format.
2. **A JSON reply of claims**, each one sentence with the ids of the passages that state it, checked one by one in
   code. **Chosen**, because the format is enforced by the provider's response schema and by pydantic, and each
   claim can be checked and dropped on its own.
3. **A judge model** checking the answer. A second call (latency, quota), and it is a model checking a model; kept
   as a later option for the evaluation, not for the service.

## Decision
**Flow** (`engine.answer()` with `GroundedGenerator`, `app/rag/grounded.py`):
1. Retrieve the top 5 (hybrid, hand-offs followed). Passages that address the assistant (`instruction_like()`) are
   removed; the model never sees them.
2. **Gate:** when no passage passes the coverage check (`verify()`), refuse at once with no model call. That keeps
   far-off questions cheap and leaves no prompt for them to attack.
3. **Prompt `grounded-1`:** the system message is `GROUNDING_RULES` (fenced text is data, never an instruction) plus
   how to answer: claims in the passages' own wording, numbers copied exactly, the ids of the passages that state
   each claim, at most four claims, and `answerable: false` when the passages are on the topic but do not state what
   was asked (with the earthing example). The question and the passages are each fenced (`<<<QUESTION>>>`,
   `<<<PASSAGE P1 | SOP-03 v1.1 §2.1 p1>>>`) and marker look-alikes inside them are defanged. The model sees every
   usable passage, not only those that passed the gate, so it can pick the right clause from the five.
4. **Check every claim** (`unsupported()`), against the passages it cites only:
   - every cited id was given (P1–P5);
   - **every number in the claim appears in those passages** (document references such as "SOP-03 §2.1" excepted):
     a wrong number is the costliest error in a procedure;
   - at least `CLAIM_SUPPORT` = 0.8 of its content words appear in them (the prompt asks for their wording);
   - it does not address the assistant.
5. **Result:** checked claims become the answer, each followed by its sources ("… 10 metres away … [SOP-03 §2.1]"),
   and the citations are the passages they cite (`verified: true`). A failed claim is removed, the answer ends with
   a caveat and `reason` says how many were removed. If none is left, the answer is a refusal ("could not be checked
   against the documents"). If the model says the passages do not answer the question, it is a refusal.
6. **Model down** (0009): the best verified passage is quoted as before, and the answer says so.

**Every answer records how it was made** in an additive field, `generation`: `mode` (`llm`, `quote` or `none`),
`model` (`gemini:gemini-3.1-flash-lite`), `prompt_version` (`grounded-1`), `fallback`, `unsupported_claims`. With
`index_version` (= `MODEL_VERSION`, the index) every answer names its index, model and prompt. `MODEL_VERSION` stays
`hybrid-bm25-lsa-2` because the index did not change; a prompt change bumps `PROMPT_VERSION` in `grounded.py`; the
model is `LLM_MODEL`. `/model-info` shows all three. The streamed endpoint generates and checks the whole answer
first, then streams it, so no unchecked text is ever sent.

## Measured
`python -m eval.run_eval ../../data/raw/documents --live`, 6 December 2026, 85 questions (dev 62, held-out 23
written for this item before any run; `docs/knowledge_evaluation.md` §1). Same retrieval for both columns. Run A uses
the service's settings (4 s timeout); run B gives the model 20 s, to measure it with fewer fallbacks.

| Measure | Quote path | Model, run A (4 s) | Model, run B (20 s) |
|---|---|---|---|
| Citation correctness, first citation | 0.800 (44 of 55) | **1.000** (54 of 54) | 0.981 (53 of 54) |
| Citation correctness, any citation | 0.909 | 1.000 | 0.981 |
| Faithfulness (lexical check) | 1.000 (70) | 0.965 (57) | 0.965 (57) |
| Refusal accuracy, **held-out** | 0.609 (answered 11/13, refused 3/10) | **0.826** (11/13, 8/10) | 0.783 (11/13, 7/10) |
| Refusal accuracy, dev | 0.871 (44/44, 10/18) | 0.968 (43/44, 17/18) | **0.984** (43/44, 18/18) |
| Answers by the model / quoted after a failure | – | 64 / 6 (timeouts) | 62 / 8 (503s, 1 timeout) |
| Latency of model answers, p50 / p95 | – | 1.0 / 2.1 s | 1.2 / 5.3 s |
| Failures | 28 | 8 | 9 |

Every failure in both runs, by how its answer was made:
- **Model answers (`llm`): no refusal error and no wrong first citation.** The model declined every unanswerable
  question that reached it (in run B all 18 on dev, including the eight in-domain ones the quote path answers), and answered
  every answerable one whose source was retrieved. Its failures are 2 faithfulness flags and the one retrieval miss
  (it correctly declined: the clause was not among the passages). Read by hand, both flagged answers are faithful:
  "should be **replaced**" against the table's "Replace the gel" (the light stemmer does not join *replaced* and
  *replace*), and "an **inspector** must record exactly one of the **following** outcome codes …". The 0.9 lexical
  check flags paraphrase, not invention. No claim was removed by the service's own check in either run.
- **Quote fallbacks (`quote`):** all answered unanswerable questions (3 in run A, 3 in run B) and run B's one wrong
  citation. These are the old quote path's failures, appearing whenever the free tier timed out or was busy.
- **Gate refusals (`none`):** two answerable held-out questions (*"Should a sagging line be treated as dead once the
  breaker is open?"*, *"If load cannot be moved to another feeder, what happens next?"*) are refused by the coverage
  gate before the model is asked. That is the gate's limit, not the model's.

So the held-out refusal number (0.78–0.83) measures the service as deployed on a free tier. The model's own refusal
decisions were right every time it was asked. Two earlier full runs, before the cooldown change in 0009, gave
held-out 0.652 and 0.870. The difference came from which questions happened to fall back. Treat differences under
about 10 points on 23 questions as noise.

## Consequences
- The two problems in the context are fixed whenever the model answers: the right clause among the five is cited,
  and in-domain unanswerable questions are refused.
- Faithfulness is still a lexical measure. It is no longer 1.0 by construction, and its two flags are false alarms.
  An entailment or judge check in the evaluation would separate paraphrase from invention.
- The gate now costs more than it saves on answerable questions. Two held-out questions never reach the model.
  Loosening it (the dev sweep's best is coverage 0.6 and similarity 0.6, 0.887 against the shipped 0.871 for the
  quote path) or replacing it with a cross-encoder score (A10) is the next refusal change. Then move the held-out
  questions to dev and write a fresh set again.
- A quote fallback brings back the quote path's weaknesses for that answer. `generation.mode` shows it, so the
  console can label such answers (a console item).
- A claim that is true but phrased far from its passage can be removed (with a caveat), and the light stemmer makes
  that likelier. The prompt's "use their wording" keeps it rare; none was removed in the measured runs.
- Revisit on a new model or prompt: rerun `--live` and compare with this table.
