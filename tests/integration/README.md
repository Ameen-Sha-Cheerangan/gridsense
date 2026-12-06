# Integration tests

End-to-end scenarios against the running Compose stack, through the gateway (brief 9.1, Figure 7). CI runs them
on every pull request and push to `main`, after the smoke test. Per-service contract tests live in each
service's `tests/test_contract.py`.

## Scenarios (`test_scenarios.py`)
| Test | What it proves |
|---|---|
| `test_errors_share_one_envelope` | every service answers errors as `{code, message, request_id}` |
| `test_roles_are_enforced` | no token gives 401, the wrong role gives 403 |
| `test_1_loaded_data_reaches_the_forecast` | loaded data comes out of the forecast API with a model version |
| `test_1b_every_model_has_a_champion_without_training` | both models have a champion after the first start; with `INTEGRATION_FRESH_STACK=1` (CI) both are the stand-ins that need no training |
| `test_2_inspection_outcome_becomes_a_label` | feedback in the Anomaly API is stored in `inspection_labels` |
| `test_3_knowledge_cites_and_refuses` | a cited answer for an in-scope question, a refusal for an out-of-scope one |
| `test_agent_triage_on_the_language_model_path` | with `LLM_API_KEY` on the stack, the model extracts and plans and the plan names the extractor, planner, prompts and model; skipped with no key (CI) or when the provider was not up for that run (a free-tier 429), with the reason |
| `test_agent_falls_back_to_the_rules_when_the_model_is_down` | agent-api restarted with a model configured but unreachable (`llm_down.yaml`): the run still ends in a plan, the rules extract and plan, and the limitations and a `planner` step say what was handed over and why; agent-api is put back afterwards. Needs `INTEGRATION_DEGRADED=1`, no key |
| `test_knowledge_answer_is_not_changed_by_an_injected_document` | an uploaded PDF that gives the assistant orders leaves the answer's sources and refusal flag unchanged and its claim out of the answer; the document is deleted and knowledge-api restarted afterwards. Needs `INTEGRATION_DEGRADED=1` |
| `test_4_triage_approve_ticket_audit` | a complaint is triaged, approved by a named user, ticketed once, audited |
| `test_4b_approving_twice_dispatches_once` | a ticket is drafted at triage; an approval with edits dispatches the chosen crew; the same request again gets the same answer, another decision 409; Postgres holds one dispatch, one audit entry, the crew `dispatched`, the ticket `open` |
| `test_rate_limit_is_per_user` | a burst of triages from one user gets 429 with the error envelope after 10 in a minute; another user still gets 202 (decision record 0015) |
| `test_5_agent_degrades_when_forecast_is_down` | with forecast-api stopped, triage still returns a plan with the limitation recorded |
| `test_6_database_down_gives_an_escalated_run` | with the database stopped, triage answers 202 with an escalated run (no feeder guessed), readable at once; it is stored in `agent_runs` when the database is back |

## Run them
```bash
docker compose up -d       # the scheduler's first start loads the data and registers stand-in champions (~5 min):
docker compose logs -f scheduler | grep -m1 "first start: done"
python -m pytest tests/integration -q                         # skips everything if the gateway is not answering
INTEGRATION_DEGRADED=1 python -m pytest tests/integration -q  # also the cases that stop or restart a container (model down, injected document, 5, 6); CI sets this
INTEGRATION_FRESH_STACK=1 python -m pytest tests/integration -q  # after down -v: both champions must be the stand-ins; CI sets this
```
Settings: `GATEWAY_URL` (default http://localhost:8080) and `DEMO_PASSWORD` (read from `.env` when not set).

## What is left
- The agent's scenario suite is in `services/agent/eval/` (in-process, fake tools); the stack-level model cases are
  the three above.
