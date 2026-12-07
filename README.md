# GridSense: distribution control-room platform

GridSense is one product for an electricity distribution utility. It forecasts feeder demand, ranks meters worth
inspecting, answers questions from operating procedures with citations, and turns customer complaints into plans
that a named person approves. Everything starts from one Docker Compose command and is used through one React
console. The full brief is `docs/GridSense_Capstone_Project_Brief.pdf`.

## How it fits together
```
browser ──> gateway (nginx, :8080) ──┬─ console (React)                     static files
                                     ├─ /api/v1/auth, /platform  ─> platform-api   login, pipeline, drift, models, gate
                                     ├─ /api/v1/anomalies        ─> anomaly-api    meter ranking (machine learning)
                                     ├─ /api/v1/forecast         ─> forecast-api   feeder load forecast
                                     ├─ /api/v1/ask, /documents  ─> knowledge-api  cited answers (RAG)
                                     └─ /api/v1/triage, /runs    ─> agent-api      complaint triage, calls the other three
shared:  Postgres (tables in contracts/tables.sql) · MLflow (runs, registry, champion alias) · Azurite (raw CSVs)
jobs:    migrate (schema) · pipeline (clean and load) · scheduler (first start: load + stand-in champions; nightly: load, score errors, monitor, score; never trains)
watch:   Prometheus (:9093, 9 alert rules) · Grafana (:3001, "GridSense platform health")
```
The architecture note with its diagram is [`docs/architecture.md`](docs/architecture.md).
Services never import each other's code. They talk over HTTP and through the shared tables. Each one checks the
login token itself, returns errors as `{code, message, request_id}`, and exposes `/health`, `/ready`,
`/model-info` and `/metrics`.

## Run it
```bash
cp .env.example .env                       # fill in the passwords; any values work locally
docker compose up -d --build               # whole stack; console at http://localhost:8080
docker compose logs -f scheduler | grep -m1 "first start: done"   # fresh stack: data loaded, stand-in models (~5 min)
docker compose exec scheduler python -m pipeline.scheduler --once   # one nightly cycle now
docker compose down                        # stop; add -v only to wipe the database
```
If the console shows a 502 right after a rebuild, run `docker compose restart gateway`.

| What | Where |
|---|---|
| Console | http://localhost:8080 (users `operator`, `engineer`, `planner`, `admin`; password `DEMO_PASSWORD` from `.env`) |
| API docs (platform) | http://localhost:8080/docs |
| MLflow | http://localhost:5000 |
| Prometheus · Grafana | http://localhost:9093 · http://localhost:3001 |
| Postgres | localhost:5432, database `gridsense` (read-only notebook user `app_rw`) |
| Raw CSVs (Azurite blob storage) | 127.0.0.1:10010, containers `gridsense-raw`, `gridsense-processed`; upload in Platform Health |

## Check it by hand
```bash
scripts/smoke.sh                                   # every service answers /health and /ready
python -m pytest tests/integration -q              # 7 end-to-end scenarios against the running stack
cd services/<service> && python -m pytest -q       # unit and contract tests, no Docker needed
cd console && npx tsc -b && npm run build          # console type check and build
python -m ruff check services tests --select E,F,W --ignore E501
```
Get a token for curl (admin passes every role check):
```bash
TOKEN=$(curl -s -X POST localhost:8080/api/v1/auth/login -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<DEMO_PASSWORD>"}' | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -s localhost:8080/api/v1/auth/me -H "Authorization: Bearer $TOKEN"
```
Each folder's README has its own "Check it by hand" section.

## State on 5 December 2026
| Area | Folder | Runs today | Main thing left |
|---|---|---|---|
| Platform and MLOps | `services/platform/`, `infra/`, `.github/` | pipeline with quarantine, scheduler, model gate and rollback, drift, alerts, CI with image publishing | CODEOWNERS (not added yet) |
| Anomaly detection (ML) | `services/anomaly/` | Isolation Forest + logistic regression blend, reasons, feedback loop | two brief features, evaluation report, model card |
| Load forecasting (DL) | `services/forecast/` | ridge baseline, WAPE 5.4% | the deep sequence model, error analysis, model card |
| Knowledge assistant (RAG) | `services/knowledge/` | hybrid search, citations, refusal, streaming | 40+ questions, full metrics, real embeddings, LLM answer, injection test |
| Operations agent | `services/agent/` | tools over HTTP, priority in code, approval, tickets, audit, Gemini extraction and tool choice with the rules as fallback, 74-scenario suite | rate limits; versions and hand-overs in the console (B13) |
| Console | `console/` | six panels, role-aware, four view states | component tests |

CI on `main` runs lint, the tests of each changed service, a Compose build, the full-stack scenarios and image
publishing to ghcr.io.

## Folder map
```
contracts/          shared tables, conventions, OpenAPI file per service
data/               raw data and documents supplied by the programme (read only)
services/<name>/    one FastAPI service each; _template/ to start a new one
console/            the React application, one panel per area
infra/              Compose stack, gateway, database init and migrations, monitoring
scripts/            smoke.sh, deploy.sh (deploy with rollback to the previous image tag)
tests/integration/  end-to-end scenarios on the running stack
docs/               brief, decision records, runbook, data quality report, templates
```

## How we work
1. `cp .env.example .env` and fill in the passwords. Never commit `.env`, tokens, generated data or model files.
2. Branch from `main` as `<yourname>-<feature>`, commit often, open a pull request; CI must pass before merging.
3. Stay inside your folder. Changes to `contracts/`, `infra/`, `.github/` or another service are agreed first.
4. Keep response shapes (the console, the agent and `tests/test_contract.py` depend on them); adding is fine.
5. Record real choices in `docs/decisions/` with the templates in `docs/templates/`.
6. Using a coding assistant? Point it at `CLAUDE.md` and the README of the folder you work in.

**Deadline:** every part merged by Monday 7 December 2026; demo on Wednesday 9 December.
