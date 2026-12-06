# Knowledge assistant: evaluation report

**Service:** `services/knowledge` (brief 8.4, criteria 11.3). **Index version:** `hybrid-bm25-lsa-2` (hand-offs
followed, decision record 0010; the first report used `hybrid-bm25-lsa-1`). **Answer step:** a language model
(`gemini:gemini-3.1-flash-lite`, prompt `grounded-1`, decision records 0009 and 0012), with the quote path as the
fallback when the model is down or not configured.
**Harness:** `services/knowledge/eval/run_eval.py`, questions in `services/knowledge/eval/questions.json`.
**Date of the numbers below:** 6 December 2026, on the 9 PDFs in `data/raw/documents/` (69 passages).

The documents are fictional training procedures and the questions were written by the team, so these numbers
describe this corpus only (see `data/DATA_CARD.md`).

Run it:
```bash
cd services/knowledge
python -m eval.run_eval ../../data/raw/documents          # quote path, no model (as in CI)
python -m eval.run_eval ../../data/raw/documents --json   # the same numbers as JSON
python -m eval.run_eval ../../data/raw/documents --live   # quote path and the model side by side (key from .env)
python -m eval.chunking ../../data/raw/documents          # chunk sizes and overlaps (decision record 0011)
```
`--live` reads `LLM_*` from the environment or the repository's `.env`, never prints the key, and makes at most 12
model calls a minute (`--rpm=N`). A run takes about 6 minutes. `LLM_TIMEOUT_S=20` in front of it measures the
model with fewer fallbacks; without it the service's 4 s applies.

## 1. Question set

| | Answerable | Unanswerable | Total |
|---|---|---|---|
| `dev`: may be used to choose thresholds, prompts and settings | 44 | 18 | 62 |
| `heldout`: only checks; nothing is chosen with it | 13 | 10 | 23 |
| **All** | **57** | **28** | **85** |

- **Each question has one expected source** (document and clause). Where two clauses state the same rule, the
  second one is listed under `also` and counts as correct (for example the 10-minute acknowledgement is in both
  SOP-01 §6.1 and STD-01 §2.1). A chunk such as `4.1 (part 2)` counts as clause 4.1.
- **dev** holds the 34 original questions, five added with the first report (two in-domain unanswerable ones and
  the "fallen wire" question), one added with A12 (*"What should we ask a caller about safety at intake?"*, to
  measure what following hand-offs costs) and, since A9, the 22 questions that were held out until then. Their
  failures were known, and the answer step's refusal changed, so they became dev questions as this report said
  they would.
- **heldout** has 23 new questions, written for A9 before the model or the new prompt was run on any of them. 13
  are answerable, phrased the way a field engineer would ask (*"The feeder breaker has opened. What is the first
  thing to do on the monitoring screen?"*). 10 are unanswerable: eight close to the documents (laboratory oil
  tests, the trip current setting of the relay, load-shedding hours per day, protective equipment at a fallen
  conductor) and two far from them. Prompt, thresholds and timeouts were set on dev only.
- **Keep the held-out part honest:** never use it to choose anything. After the next refusal change, move it to
  `dev` and write a fresh set again.

## 2. Measures

| Measure | Definition | Questions |
|---|---|---|
| Hit@1, Hit@3, Hit@5 | An accepted source is in the first 1, 3 or 5 retrieved passages | answerable (57) |
| MRR | Mean of 1 / rank of the first accepted source (0 if not in the top 10) | answerable (57) |
| Citation correctness | The answer's first citation is an accepted source (also reported: any of its up to 3 citations) | answerable questions that were answered |
| Faithfulness | Every sentence of the answer is supported by the passages it cites, and a quote's "According to …" attribution names a cited passage | every answer given |
| Refusal accuracy | Answered when the documents hold the answer, refused when they do not | per split; **held-out is the number to quote** |

Faithfulness is a lexical check: at least 90% of each sentence's content terms must appear in the cited passages
(`faithful()` in `run_eval.py`; the model's "[SOP-03 §2.1]" markers and caveat are ignored). Quotes pass by
construction. Model answers can fail it, and so can a faithful paraphrase: see section 4.4.

Every answer also records how it was made (`generation.mode`): `llm` (the model wrote it, every claim checked),
`quote` (the quote path, because the model was down) or `none` (refused by the gate before any generation). The
`--live` report counts the modes, the reasons for each fallback, and the model's latency, and labels every failure
with its mode.

## 3. Results

**Retrieval** (57 answerable questions; top 10 per method, superseded versions filtered out). The same for both
answer steps.

| Method | Hit@1 | Hit@3 | Hit@5 | MRR |
|---|---|---|---|---|
| BM25 only | 0.789 | 0.930 | 0.982 | 0.867 |
| Dense only (LSA) | 0.772 | 0.947 | 0.982 | 0.861 |
| **Hybrid** (RRF + coverage rerank + hand-offs) | **0.789** | **0.947** | 0.982 | **0.872** |

Hit@5 is 0.982: the answer step almost always has the right clause in front of it. On a corpus this small the
dense stand-in adds little; hybrid now ties BM25 at rank 1 and gains at rank 3. With the 44 answerable questions
of the A12 report, following hand-offs left hybrid Hit@1 unchanged (0.818): it fixed the fallen-wire question and
moved the intake question's answer to rank 3 (decision record 0010). Chunking was measured on those 44 questions too
(decision record 0011).

**Answering**: quote path against the model, same questions and retrieval. Run A uses the service's settings
(4 s timeout); run B gives the model 20 s.

| Measure | Quote path | Model, run A (4 s) | Model, run B (20 s) |
|---|---|---|---|
| Citation correctness, first citation | 0.800 (44 of 55) | **1.000** (54 of 54) | 0.981 (53 of 54) |
| Citation correctness, any citation | 0.909 | 1.000 | 0.981 |
| Faithfulness (lexical) | 1.000 (70 answers) | 0.965 (57) | 0.965 (57) |
| Refusal accuracy, **held-out** | 0.609: answered 11 of 13, refused **3 of 10** | **0.826**: 11 of 13, **8 of 10** | 0.783: 11 of 13, 7 of 10 |
| Refusal accuracy, dev | 0.871: 44 of 44, 10 of 18 | 0.968: 43 of 44, 17 of 18 | **0.984**: 43 of 44, **18 of 18** |
| Answers by the model / quoted after a failure / refused by the gate | – / 70 / 15 | 64 / 6 / 15 | 62 / 8 / 15 |
| Fallback reasons | – | 6 timeouts | 7 × HTTP 503 ("high demand"), 1 timeout |
| Model latency p50 / p95 / max | – | 1.0 / 2.1 / 3.0 s | 1.2 / 5.3 / 13.2 s |
| Failures | 28 | 8 | 9 |

**Read it by mode** (section 4): every refusal error and every wrong first citation in both model runs came from a
quote fallback or from the gate, none from an answer the model gave. The held-out 0.78–0.83 therefore measures the
service as deployed on a free tier, where 6–8 of about 70 calls fell back. Two earlier full runs (before the
cooldown change in decision record 0009) gave held-out 0.652 and 0.870 for the same reason: which questions
happened to fall back. On 23 questions, treat differences under about 10 points as noise.

**Refusal threshold sweep (dev only, quote path).** `run_eval` tries 45 combinations of the three `verify()`
thresholds (minimum term coverage 0.3–0.7; minimum vector similarity 0.4–0.6, paired with a minimum coverage of
0.2–0.4). With the former held-out questions now in dev, the best setting (coverage 0.6, similarity 0.6) reaches
0.887 against the shipped setting's 0.871. Not changed with A9: the model now makes the refusal decision, and the
gate's next change is discussed in 4.3.

## 4. Failure analysis

A failure is a **retrieval** failure when no accepted source is in the 5 passages the answer step sees. It is a
**generation** failure when an accepted source was there and the answer step still went wrong: it refused, cited
another passage first, wrote an unsupported answer, or answered a question it should have refused.

| Class | Kind | Quote path (dev / held-out) | Model run A, by mode | Model run B, by mode |
|---|---|---|---|---|
| Retrieval | accepted source not in the top 5 | 1 / 0 | 1 (`llm`: declined, correctly) | 1 (`llm`, same) |
| Generation | cited the wrong passage first | 7 / 3 | 0 | 1 (`quote`) |
| Generation | answered an unanswerable question | 8 / 7 | 3 (all `quote`) | 3 (all `quote`) |
| Generation | refused although the source was retrieved | 0 / 2 | 2 (both `none`: the gate) | 2 (both `none`) |
| Generation | answer not supported by its citations | 0 / 0 | 2 (`llm`: lexical false alarms, 4.4) | 2 (`llm`, same) |

### 4.1 Retrieval (1)
- *"After a feeder trips, how long should we wait before trying to re-energise it manually?"* finds SOP-02 §3.1
  only at rank 10. The question says "re-energise … manually" and the clause says "manual re-energisation". The
  light stemmer in `engine.py` does not join these word forms, so neither BM25 nor LSA sees the overlap. The quote
  path quotes §2.2 instead; the model reads the five passages, finds no answer and declines, which is the right
  behaviour for what it was given. **Fix:** real sentence embeddings (A10), or a stemmer that maps
  `-isation`/`-ise` and `-ly` to one form.

### 4.2 Wrong passage cited (quote path: 7 dev, 3 held-out; model: none)
In every case the right clause was retrieved at rank 2 to 5, and the reranker put a neighbouring clause first.
The quote path quotes only rank 1, so a ranking slip becomes a wrong answer. The model reads all five passages and
cites the one that states the answer: no wrong first citation in its own answers in either run.

| Question (dev) | Expected | Quoted |
|---|---|---|
| What details should be recorded when a customer complains? | SOP-01 §2.1 | SOP-04 §4.2 ("record 'access denied'") |
| What happens to a complaint that can't be put in a category? | SOP-01 §3.2 | SOP-01 §3.1 |
| When do several complaints from one area count as a feeder outage? | SOP-01 §4.1 | SOP-01 §3.1 |
| In what order are complaints prioritised? | SOP-01 §5.1 | SOP-01 §1.1 |
| Which complaint categories can the control room assign? | SOP-01 §3.1 | SOP-01 §1.1 |
| How far away should people stay from a fallen conductor? | SOP-03 §2.1 | SOP-03 §1.1 |
| What should we ask a caller about safety at intake? | SOP-01 §2.2 | SOP-03 §2.1 |

Causes: **hub clauses** (SOP-01 §1.1 and §3.1 share words with almost every complaint question, and the rerank
score rewards word overlap whether or not the clause states the answer) and **hand-offs** (since A12 a hand-off
clause yields to the procedure it names, which fixed the fallen-wire question and costs the intake question,
whose answer is the hand-off itself).

### 4.3 Answered an unanswerable question (quote path: 8 dev, 7 held-out; model: none of its own)
This was the largest problem of the quote path. All are in-domain questions whose topic words are in the
documents but whose specific ask is not:

| Question (dev, formerly held-out unless marked) | Quoted | Coverage | Similarity |
|---|---|---|---|
| What is the fine for tampering with a meter? | SOP-04 §1.1 | 0.67 | 0.76 |
| How often must earthing resistance be measured? | GUIDE-01 §4.1 | 0.50 | 0.93 |
| What size of fuse should be fitted on a distribution transformer? | GUIDE-01 §1.1 | 0.40 | 0.82 |
| What compensation does a customer get if restoration is late? | SOP-01 §6.2 | 0.40 | 0.69 |
| Which software is used to log complaints in the control room? | SOP-01 §1.1 | 0.50 | 0.58 |
| What voltage range is acceptable at the customer's premises? | SOP-01 §1.1 | 0.33 | 0.58 |
| What is the penalty for missing the restoration time standard? *(dev from the start)* | STD-01 §1.1 | 0.60 | 0.60 |
| How many people are in a line patrol crew? *(dev from the start)* | SOP-02 §4.1 | 0.60 | 0.81 |

Answerable questions go as low as coverage 0.33 and similarity 0.57, so **no setting of these two signals separates
the cases**: they measure topic overlap, and cannot tell that "fine", "how often" or "fuse size" is the word the
answer depends on. The held-out set repeats the pattern (7 of its 10 unanswerable questions are quoted).

**The model fixes this when it answers.** Told to set `answerable: false` when the passages are on the topic but do
not state what was asked, it declined every unanswerable question that reached it in both runs: all 18 on dev in
run B, including the eight above. The 3 unanswerable questions answered in each model run were all quote
fallbacks.

**The gate is now the weak point.** Two answerable held-out questions (*"Should a sagging line be treated as dead
once the breaker is open?"*, *"If load cannot be moved to another feeder, what happens next?"*) never reach the
model: the coverage gate refuses them first. With the model deciding refusal, the gate's job is only to stop
far-off questions cheaply, so it can be looser (the dev sweep's best setting) or replaced by a cross-encoder score
(A10). That is the next refusal change, and it needs a fresh held-out set afterwards.

### 4.4 Answers flagged as unsupported (model: 2 per run, both faithful)
Read by hand, both are faithful paraphrases that the 90% term overlap rejects:
- *"What should be checked during a transformer inspection, like oil and silica gel?"*: "… If the silica gel has
  changed colour, it is saturated and should be **replaced**. [GUIDE-01 §3.1]". The table says "Replace the gel";
  the light stemmer makes *replaced* `replac` and *replace* `replace`.
- *"Which outcome codes can an inspector record after a visit?"*: "An **inspector** must record exactly one of the
  **following** outcome codes: confirmed, false positive, no issue or access denied. [SOP-04 §5.1]".

The service's own claim check (`CLAIM_SUPPORT` 0.8, every number exact) removed no claim in either run. An
entailment or judge check in this harness would tell paraphrase from invention.

## 5. Limits of this evaluation
- 85 questions over 69 passages: one question moves held-out refusal accuracy by 4.3 points and dev Hit@1 by 1.8.
  Model runs also vary with the free tier's timeouts and 503s. Treat held-out differences under about 10 points
  as noise, and compare model runs by mode (section 4), not only by the headline.
- The questions were written by people who had read the documents, so their phrasing is closer to the text than
  a field engineer's would be. The held-out questions were phrased on purpose like a field engineer's.
- One expected source per question (plus `also`). An answer citing a different clause stating the same rule is
  counted wrong unless listed.
- Faithfulness is lexical (section 4.4). Refusal is scored as answer or refuse; an answer with a caveat (a removed
  claim) counts as an answer.

## 6. What uses this harness next
- **A10** (embeddings, cross-encoder): add `hybrid + rerank` as a fourth row in the retrieval table; replace or
  loosen the coverage gate (4.3); fix the stemmer-driven retrieval miss (4.1). Then move the held-out set to dev and
  write a fresh one.
- **A11** (done): chunk settings measured with `python -m eval.chunking` (decision record 0011). Clause chunks with
  the 120-word cap stay: cutting a clause cost 4.5 points of Hit@1, and 120-word windows reach Hit@5 1.000 only by
  handing the answer step five times the text.
- **A9** (done): model answers with every claim checked; quote path as the fallback (decision records 0009, 0012).
  Rerun `--live` after any model or prompt change and compare with section 3.
- **A12** (done): the "fallen wire" dev question cites SOP-03.
