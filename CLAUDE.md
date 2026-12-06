# GridSense: instructions for coding assistants

GridSense is a control-room platform for an electricity distribution utility: a data pipeline, four intelligent
services (anomaly detection, load forecasting, RAG knowledge assistant, operations agent), a platform API, and a
React console, all started by Docker Compose. The full brief is `docs/GridSense_Capstone_Project_Brief.pdf`.

## Before changing anything
1. Read the `README.md` of the folder you are asked to work in. Its "Current state" section says what already runs,
   what to build next, and what the rest of the system needs from it.
2. Read the matching API contract in `contracts/api/<service>.yaml` and the shared tables in `contracts/tables.sql`.
3. Work on a branch named `<yourname>-<feature>` from `main`. Never commit to `main` directly.

## Rules
- Stay inside the folder you were asked to change. Do not edit `contracts/`, `infra/`, `.github/`, another service's
  folder or `services/platform/` unless the task says so; propose the change instead.
- Keep every endpoint's request and response shape. Adding fields or endpoints is fine; renaming or removing breaks
  the console, the agent and the service's `tests/test_contract.py`.
- Models are trained offline (Google Colab or a stronger machine) from an exported snapshot, then imported as
  challenger and gated (`docs/decisions/0005-models-trained-offline.md`; anomaly: `app/offline/`). `docker compose up`,
  the scheduler and CI never train. The API only loads the current champion. Never train inside a request.
- Keep the evidence the model gate checks (listed in the anomaly and forecast READMEs): the gate metric,
  `sanity_passed`, the cost metrics, the lineage tags and the fixed holdout. Without them a new model is never served.
- Services talk to each other only over HTTP through their APIs and through the shared Postgres tables.
- Never commit `.env`, secrets, API keys, generated data, model files or notebook outputs. Copy `.env.example` to `.env`.
- Every service keeps the shared error envelope `{code, message, request_id}`, `/health`, `/ready` and `/model-info`.
- Bump `MODEL_VERSION` for the service in `infra/docker-compose.yml` when its model, index or prompt changes.
- Record each real choice (method, feature, threshold, model) in `docs/decisions/` using `docs/templates/`.

## Run and check
```bash
cp .env.example .env                      # fill in the passwords; any values work locally
docker compose up -d --build              # whole stack; console at http://localhost:8080
docker compose run --rm pipeline          # load the data once (about 4 minutes)
cd services/<service> && python -m pytest -q   # unit and contract tests for one service
cd console && npx tsc -b && npm run build      # console type check and build
python -m pytest tests/integration -q          # end-to-end scenarios, with the stack running
```
Bring in a new anomaly model: export, train in Colab, import, gate (`docs/runbook.md`, "Train a model offline").
The forecast model, until its import exists: `POST /api/v1/forecast/runs?retrain=true` (admin token from
`POST /api/v1/auth/login`). Then gate it from the console (Platform Health) or
`POST /api/v1/platform/models/<name>/gate`. MLflow is at http://localhost:5000.

## Where things are
| Area | Folder | Brief section |
|---|---|---|
| Platform, data pipeline, model gate, monitoring | `services/platform/`, `infra/` | 8.1 |
| Anomaly detection (machine learning) | `services/anomaly/` | 8.2 |
| Load forecasting (deep learning) | `services/forecast/` | 8.3 |
| Knowledge assistant (RAG) | `services/knowledge/` | 8.4 |
| Operations agent | `services/agent/` | 8.5 |
| Console (React, TypeScript) | `console/` | 7 |
| Operations guide | `docs/runbook.md` | |

## Before opening a pull request
Run the service's tests and the console build if you touched it, fill in `.github/pull_request_template.md`,
and for a model change give its metric on the fixed holdout next to the current champion's and the baseline's.
