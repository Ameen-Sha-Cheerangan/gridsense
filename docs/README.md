# docs

| File | What it is |
|---|---|
| `GridSense_Capstone_Project_Brief.pdf` | The brief: architecture, flows, standards per area (section 8), evaluation (sections 10 to 11) |
| `architecture.md` | One-page architecture note: the diagram (gateway, services, Postgres, the agent's tool calls, the model gate), how a request flows, where each choice is explained |
| `runbook.md` | Start, stop and check; how to tell it is unhealthy; service down; database down; failed pipeline; model rollback; gate decisions; stale feeder; drift; failed migration; escalation |
| `data_quality_report.md` | Written by every pipeline run: rows read, loaded and quarantined by reason, fixes applied |
| `decisions/0001-cleaning-rules.md` | How each raw-data problem is cleaned, and why |
| `decisions/0002-gateway-auth-and-cors.md` | One gateway, token checked in every service, CORS allow-list |
| `decisions/0003-model-gate.md` | The written model-gate policy: the checks, margins, budgets, holdouts, rollback |
| `decisions/0004-drift-and-staleness.md` | Drift detectors, thresholds, staleness and the retraining triggers |
| `decisions/0005-models-trained-offline.md` | Models are trained offline: snapshot export, Colab training, import as challenger after re-scoring on the fixed holdout, then the gate |
| `decisions/0006-agent-tools-and-planner.md` | Typed agent tools; a planner proposes the next tool from observations, code checks and runs it; what code decides |
| `decisions/0007-step-and-time-budget.md` | The agent's step and time budget, set from the measured tool paths of all 1,602 complaints |
| `decisions/0008-agent-guardrails-and-execution.md` | Agent guardrails: side effects by tool, approval with edits, idempotent dispatch, retries, degraded mode with the database down |
| `decisions/0009-language-model.md` | The language model: hosted Gemini (`gemini-3.1-flash-lite`) behind one small `httpx` client configured from `.env`; timeout, cooldown, free-tier privacy with synthetic data, quoting when it is down |
| `decisions/0010-knowledge-documents-and-index.md` | Knowledge index built at start and checked by `/ready`; uploaded PDFs kept in Postgres and indexed at once; versions; `index_version` from `MODEL_VERSION`; hand-off clauses yield to the procedure they name |
| `decisions/0011-chunking.md` | Chunk sizes and overlaps measured (clause chunks against fixed windows): clause chunks, 120-word cap, 20-word overlap |
| `decisions/0012-grounded-answers.md` | Grounded answers: claims with passage ids, every claim checked in code (numbers, wording), caveat or refusal; measured against the quote path |
| `decisions/0013-agent-language-model.md` | The agent's Gemini extractor and planner: what each sees, code's checks, the hand-over to the rules, versions on every run, measured against the rules |
| `decisions/0014-holiday-calendar-q4-2024.md` | Holidays for October to December 2024: a documented supplement loaded with the raw calendar; source, and why the dates are illustrative |
| `decisions/0016-priority-weights.md` | A reason for each priority weight (1.0, 3.0, 5.0, 0.5) from SOP-01's order and the data's ranges; the one case where the sum breaks the order |
| `decisions/0017-retrieval-and-refusal-gate.md` | Knowledge retrieval: hybrid (BM25 and LSA, fused and reranked) against each alone; the refusal gate's thresholds against the dev sweep |
| `decisions/0018-custom-scheduler.md` | A small Python scheduler instead of Airflow: one fixed nightly chain, retries, first start, tested |
| `decisions/0019-vector-store.md` | No vector database: passage vectors in the knowledge service's memory, rebuilt from Postgres and the PDFs |
| `decisions/0020-embedding-model.md` | The embedding model: LSA (NumPy only) as a stand-in for sentence embeddings, measured against BM25 and hybrid |
| `decisions/0021-no-agent-framework.md` | No agent framework: the agent's own control loop, where every guarantee is code |
| `decisions/0023-answer-feedback.md` | Feedback on knowledge answers: a table of its own with the answer as the client shows it, for reviewing answers, never for training |
| `agent_evaluation.md` | Operations agent scenario suite: 74 scenarios run 5 times each, the six measures of brief 8.5, failure analysis; the Gemini extractor and planner against the rules (§9) |
| `prompt_card_agent.md` | Prompt card for the agent's extractor and planner: versions, inputs, schemas, what code checks after the model, known failures |
| `index_card_knowledge.md` | Index card for the knowledge assistant: documents, chunking, retrieval, refusal, measured numbers, limits |
| `knowledge_evaluation.md` | Knowledge assistant evaluation: 85 questions with a fresh held-out split, the five measures for the quote path and the language model, failure analysis (retrieval, generation, fallback) |
| `templates/` | Decision record, model card, runbook entry, data quality report, X-factor proposal |

## Documents still to write (brief 9.4)
Number new decision records from 0009 and copy the template from `templates/`.

| Area | Missing |
|---|---|
| Anomaly detection | model card; evaluation report; decisions on features, blend and cut-off |
| Load forecasting | model card; error analysis; decisions on architecture, windows, scaling, weather |

Every report on results says the data is synthetic and cites `data/DATA_CARD.md` (brief 5.3).
