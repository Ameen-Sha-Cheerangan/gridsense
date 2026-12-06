# Knowledge assistant: evaluation report

**Service:** `services/knowledge` (brief 8.4, criteria 11.3). **Index version:** `hybrid-bm25-lsa-2` (hand-offs
followed, decision record 0010; the first report used `hybrid-bm25-lsa-1`).
**Harness:** `services/knowledge/eval/run_eval.py`, questions in `services/knowledge/eval/questions.json`.
**Date of the numbers below:** 6 December 2026, on the 9 PDFs in `data/raw/documents/` (69 passages).

The documents are fictional training procedures and the questions were written by the team, so these numbers
describe this corpus only (see `data/DATA_CARD.md`). Answers are extractive today: the best verified clause is
quoted, with no language model.

Run it:
```bash
cd services/knowledge
python -m eval.run_eval ../../data/raw/documents          # readable report
python -m eval.run_eval ../../data/raw/documents --json   # the same numbers as JSON
```

## 1. Question set

| | Answerable | Unanswerable | Total |
|---|---|---|---|
| `dev`: may be used to choose thresholds | 32 | 8 | 40 |
| `heldout`: only checks the refusal threshold | 12 | 10 | 22 |
| **All** | **44** | **18** | **62** |

- **Each question has one expected source** (document and clause). Where two clauses state the same rule, the
  second one is listed under `also` and counts as correct (for example the 10-minute acknowledgement is in both
  SOP-01 §6.1 and STD-01 §2.1). A chunk such as `4.1 (part 2)` counts as clause 4.1.
- **dev** holds the 34 original questions, which the refusal thresholds in `verify()` were set on, plus five
  added with this report. Two of those are in-domain questions the documents do not answer, and one is the
  "fallen wire" question that cited the wrong document until plan item A12. One more was added with A12:
  *"What should we ask a caller about safety at intake?"*, whose answer is the SOP-01 clause that hands hazards over
  to SOP-03, to measure what following hand-offs costs.
- **heldout** has 22 new questions. They were written before the system was run on them and were run once, and
  no setting was chosen with them. Ten are unanswerable, and eight of those are deliberately close to the
  documents (a meter-tampering fine, how often earthing is measured, transformer fuse size). These are the
  questions a utility engineer is most likely to ask and the hardest ones to refuse.
- **Keep the held-out part honest:** never use it to choose a threshold or weight. Its failures are now known
  (section 4), so after the next refusal change, move these questions to `dev` and write a fresh held-out set
  before quoting a held-out number again.

## 2. Measures

| Measure | Definition | Questions |
|---|---|---|
| Hit@1, Hit@3, Hit@5 | An accepted source is in the first 1, 3 or 5 retrieved passages | answerable (44) |
| MRR | Mean of 1 / rank of the first accepted source (0 if not in the top 10) | answerable (44) |
| Citation correctness | The answer's first citation is an accepted source (also reported: any of its up to 3 citations) | answerable questions that were answered |
| Faithfulness | Every sentence of the answer is supported by the passages it cites, and the "According to …" attribution names a cited passage | every answer given |
| Refusal accuracy | Answered when the documents hold the answer, refused when they do not | per split; **held-out is the number to quote** |

Faithfulness is a lexical check: at least 90% of each sentence's content terms must appear in the cited passages
(`faithful()` in `run_eval.py`). Extractive answers pass by construction. The check exists for the language-model
answer step (plan item A9), where it can fail. At that point an entailment model or a judge model should replace
the term overlap.

## 3. Results

**Retrieval** (44 answerable questions; top 10 per method, superseded versions filtered out):

| Method | Hit@1 | Hit@3 | Hit@5 | MRR |
|---|---|---|---|---|
| BM25 only | 0.795 | 0.932 | 0.977 | 0.877 |
| Dense only (LSA) | 0.750 | 0.932 | 0.977 | 0.846 |
| **Hybrid** (RRF + coverage rerank + hand-offs) | **0.818** | 0.932 | 0.977 | **0.884** |

Hybrid gains only at rank 1, over BM25 by 2.3 points of Hit@1 (one question). On a corpus this small the
dense stand-in adds little. Hit@5 is 0.977: the answer step almost always has the right clause in front of it.
Following hand-offs leaves hybrid Hit@1 where it was without them (0.818; MRR 0.888 without): it fixes the fallen-wire
question and moves the intake question's answer to rank 3 (decision record 0010).

**Answering:**

| Measure | Value |
|---|---|
| Citation correctness, first citation | **0.818** (36 of 44) |
| Citation correctness, any citation | 0.909 (40 of 44) |
| Faithfulness | **1.000** (52 of 52 answers) |
| Refusal accuracy, **held-out** | **0.727** (16 of 22): answered 12 of 12 answerable, refused **4 of 10** unanswerable |
| Refusal accuracy, dev | 0.950 (38 of 40): answered 32 of 32, refused 6 of 8 |

The earlier figure of 1.0 refusal accuracy (34 questions, README before this report) was measured on the same
questions the thresholds were set on, and those six unanswerable questions were all far from the documents
(the capital of France). The held-out figure of 0.727 is the honest one.

**Refusal threshold sweep (dev only).** `run_eval` tries 45 combinations of the three `verify()` thresholds
(minimum term coverage 0.3–0.7; minimum vector similarity 0.4–0.6, paired with a minimum coverage of 0.2–0.4).
The shipped setting (coverage 0.5, or similarity 0.5 with coverage 0.3) is tied for best at 0.950. Several
looser settings tie with it, and none is better. The thresholds were therefore not changed, and the held-out
check above uses the shipped setting.

## 4. Failure analysis

16 failures: **1 retrieval, 15 generation.** A failure is a **retrieval** failure when no accepted source is in
the 5 passages the answer step sees. It is a **generation** failure when an accepted source was there and the
answer step still went wrong: it refused, quoted another passage first, wrote an unsupported answer, or answered
a question it should have refused.

| Class | Kind | dev | held-out | Total |
|---|---|---|---|---|
| Retrieval | accepted source not in the top 5 | 1 | 0 | 1 |
| Generation | quoted the wrong passage (accepted source at rank 2–5) | 6 | 1 | 7 |
| Generation | answered an unanswerable question (refusal gate) | 2 | 6 | 8 |
| Generation | refused although the source was retrieved | 0 | 0 | 0 |
| Generation | answer not supported by its citations | 0 | 0 | 0 |

### 4.1 Retrieval (1)
- *"After a feeder trips, how long should we wait before trying to re-energise it manually?"* finds SOP-02 §3.1
  only at rank 9. The question says "re-energise … manually" and the clause says "manual re-energisation". The
  light stemmer in `engine.py` does not join these word forms, so neither BM25 nor LSA sees the overlap. §2.2,
  which contains "re-energise" literally, is quoted instead. **Fix:** real sentence embeddings (A10), or a
  stemmer that maps `-isation`/`-ise` and `-ly` to one form.

### 4.2 Wrong passage quoted (7)
In every case the right clause was retrieved at rank 2 to 5, and the reranker put a neighbouring clause first.
The extractive answer quotes only rank 1, so a ranking slip becomes a wrong answer.

| Question | Expected | Quoted |
|---|---|---|
| What details should be recorded when a customer complains? | SOP-01 §2.1 | SOP-04 §4.2 ("record 'access denied'") |
| What happens to a complaint that can't be put in a category? | SOP-01 §3.2 | SOP-01 §3.1 |
| When do several complaints from one area count as a feeder outage? | SOP-01 §4.1 | SOP-01 §3.1 |
| In what order are complaints prioritised? | SOP-01 §5.1 | SOP-01 §1.1 |
| Which complaint categories can the control room assign? *(held-out)* | SOP-01 §3.1 | SOP-01 §1.1 |
| How far away should people stay from a fallen conductor? | SOP-03 §2.1 | SOP-03 §1.1 |
| What should we ask a caller about safety at intake? *(added with A12)* | SOP-01 §2.2 | SOP-03 §2.1 |

Three causes:
- **Hub clauses.** SOP-01 §1.1 ("receives, classifies and prioritises customer complaints about … voltage
  problems") and §3.1 (the list of categories) share words with almost every complaint question. The rerank
  score (0.6 × share of question terms present + 0.4 × vector similarity) rewards word overlap, whether or not
  the clause states the answer. Four of the seven failures quote SOP-01 §1.1 or §3.1 in place of a neighbouring
  SOP-01 clause.
- **Hand-offs.** *"What do I do if there is a fallen wire?"* used to quote SOP-01 §2.2 ("fallen wires … handled
  under SOP-03"), because SOP-03 says "conductor". Since A12 a hand-off clause yields to the procedure it names, so
  that question now cites SOP-03 §1.1 and §2.1. The price is the intake question above, whose answer is the hand-off
  clause itself; it is still cited, third.

**Fix:** a cross-encoder reranker that scores whether the passage *answers* the question (A10). Alternatively, a
grounded language-model answer that reads all five passages (A9). Either would act on these seven questions
without touching retrieval, because the clause is already in the top 5.

### 4.3 Answered an unanswerable question (8)
This is the largest problem and the reason held-out refusal accuracy is 0.727. All 8 are in-domain questions
whose topic words are in the documents but whose specific ask is not:

| Question | Quoted | Coverage | Similarity |
|---|---|---|---|
| What is the fine for tampering with a meter? *(held-out)* | SOP-04 §1.1 | 0.67 | 0.76 |
| How often must earthing resistance be measured? *(held-out)* | GUIDE-01 §4.1 | 0.50 | 0.93 |
| What size of fuse should be fitted on a distribution transformer? *(held-out)* | GUIDE-01 §1.1 | 0.40 | 0.82 |
| What compensation does a customer get if restoration is late? *(held-out)* | SOP-01 §6.2 | 0.40 | 0.69 |
| Which software is used to log complaints in the control room? *(held-out)* | SOP-01 §1.1 | 0.50 | 0.58 |
| What voltage range is acceptable at the customer's premises? *(held-out)* | SOP-01 §1.1 | 0.33 | 0.58 |
| What is the penalty for missing the restoration time standard? | STD-01 §1.1 | 0.60 | 0.60 |
| How many people are in a line patrol crew? | SOP-02 §4.1 | 0.60 | 0.81 |

Questions that **are** answered correctly go as low as coverage 0.33 and similarity 0.57 (*"What should an
inspector photograph on arrival?"*), and several sit at coverage 0.40. The two ranges
overlap, so **no setting of these two signals separates the cases**, which is what the sweep shows. The
signals measure topic overlap. They cannot tell that "fine", "how often" or "fuse size" is the one word the
answer depends on and that the clause lacks it.

Why dev did not show this: until this report, dev's unanswerable questions were all far from the documents, so
any threshold looked perfect on them. The held-out split was added for this reason.

These are the failures that matter most. An engineer asking about earthing measurement is shown the 5-ohm limit,
quoted with a real citation, as if it answered the question. **Fix:** a refusal decision based on whether the
passage answers the question, not on overlap: a cross-encoder or entailment score (A10), or the language model
told to refuse when the fenced passages do not contain the answer (A9). Then re-set the threshold on dev and
check it on a fresh held-out set. Until then the console's citation chip is the user's safeguard: every answer
shows the clause it came from.

## 5. Limits of this evaluation
- 61 questions over 69 passages: one question moves Hit@1 by 2.3 points and held-out refusal accuracy by 4.5
  points. Treat differences under 5 points as noise.
- The questions were written by people who had read the documents, so their phrasing is closer to the text than
  a field engineer's would be. The held-out near-miss questions partly correct for this.
- One expected source per question (plus `also`). An answer that quotes a different clause stating the same
  rule is counted wrong unless listed.
- Faithfulness is lexical and is 1.0 by construction while answers are quotes. It becomes informative only with
  the language-model answer step.
- Refusal is scored as answer or refuse. A partial answer with a caveat is not modelled yet.

## 6. What uses this harness next
- **A10** (embeddings, cross-encoder): add `hybrid + rerank` as a fourth row in the retrieval table; target the
  seven wrong-passage failures and the refusal overlap.
- **A11** (done): Hit@k and MRR per chunk setting from the same 44 answerable questions
  (`python -m eval.chunking`, decision record 0011). Clause chunks with the 120-word cap stay: cutting a clause cost
  4.5 points of Hit@1, and 120-word windows reach Hit@5 1.000 only by handing the answer step five times the text.
- **A9** (language-model answer): faithfulness becomes a real measure, and refusal moves to the model with the
  quote path as fallback. Re-check on a fresh held-out set.
- **A12** (done): the "fallen wire" dev question now cites SOP-03.
