# services/agent: Operations Agent squad

**Concept:** Agentic AI  
**Brief section:** 8.5

## Mission
Turn free-text outage complaints into prioritised, evidence-backed plans that a named human approves. The language model proposes. Typed code, permissions and a human decide.

## Data you use
`complaints`, `outage_events`, `crews`, `feeders`, `meters` (loaded by Platform), plus the Anomaly, Forecast and Knowledge APIs as tools. Use `complaints_labelled_examples.csv` to understand the categories.

## Endpoints you must expose
(Starter specification: `contracts/api/agent.yaml`. Every service also exposes `/health`, `/ready` and `/model-info`.)
- `POST /api/v1/triage`
- `GET /api/v1/runs`, `GET /api/v1/runs/{run_id}`, `POST /api/v1/runs/{run_id}/approve`
- `POST /api/v1/briefing`

## What you build
- Tools with schemas, permissions, timeouts and audit entries
- Agent loop with budgets and an approval gate
- Priority function in code, with tests
- Degraded behaviour when any dependency is down
- Scenario suite of at least 30 cases that you write, including ambiguous, conflicting and hostile ones
- Operations Console panel in `console/src/features/operations/`

## Your choices (justify each in a decision record)
Agent framework or none, model, prompts, scoring weights (justified).

## What you must not do
- Perform any real action without approval
- Let complaint text change the tools or permissions available
- Decide priority inside the prompt

## Standards that apply
Section 6 (FastAPI) and Section 7 (React) of the brief. Definition of done: Section 9.3. Evaluation criteria: Section 11.

## Suggested layout
```
services/agent/
  app/ (main.py, api/v1/, schemas/, services/, repositories/, core/)
  tests/
  Dockerfile
  pyproject.toml
  README.md   (replace this file with your own once you start)
```


## Current state (updated 5 December 2026)
**Area:** agentic AI. **Data:** `complaints`, `complaints_labelled_examples`,
`crews`, `outage_events`, `feeders`, `meters`; the Anomaly, Forecast and Knowledge APIs as tools (it calls them,
it never copies their logic).

**What already runs:** schema-checked extraction (category, hazard, meter, area), feeder lookup, a tool plan per
category over HTTP to the other three services (a failed call is recorded as a limitation, never a crash), a
cluster rule for repeated complaints, hazard escalation, priority computed in code with every term shown, and a
plan that waits for a named human's approval. Approval opens one ticket (a second approval gets 409) and writes
`audit_log`. `/briefing` summarises runs, peaks and meters.

**Measured:** the rules match all 40 labelled examples, but they were written while reading them, so this is not a
fair test.

**Next:** LLM extraction validated against the `Extraction` schema, the model choosing tools within a step budget,
and a scenario suite of 30+ cases (ambiguous, multilingual, conflicting and hostile complaints).

### Working on it
- Branch: `<yourname>-<feature>` (one person, one branch), pull request into `main`; CI must pass.
- Run only your service's tests: `cd services/agent && python -m pytest -q`. Run the whole stack:
  `docker compose up -d --build`, then `docker compose run --rm pipeline` once to load the data.
- Keep the response shapes in `contracts/api/agent.yaml`; `tests/test_contract.py` fails if they drift. Need a change?
  Agree it with Platform and the console first.
- Bump `MODEL_VERSION` in `infra/docker-compose.yml` when the model, index or prompt changes.
- Write your choices down in `docs/decisions/` (template in `docs/templates/`), plus a model card for a model.
