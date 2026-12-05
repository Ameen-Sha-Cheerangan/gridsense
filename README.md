# GridSense: integrated capstone starter

Five squads build one product: a control-room platform for an electricity distribution utility.
This folder is the starting skeleton. It contains structure, contracts, data and instructions. It does not contain solutions.

## Run it
```bash
cp .env.example .env          # fill in the passwords
docker compose up -d --build  # whole stack; console at http://localhost:8080
docker compose run --rm pipeline                              # load the data once (reads the CSVs from blob storage)
docker compose exec scheduler python -m pipeline.scheduler --once   # pipeline -> error scoring -> monitoring -> score or retrain + gate
```
| What | Where |
|---|---|
| Console (React) | http://localhost:8080 |
| API docs (platform) | http://localhost:8080/docs |
| MLflow | http://localhost:5000 |
| Raw CSVs (Azurite blob storage, containers `gridsense-raw`, `gridsense-processed`) | `127.0.0.1:10010`; upload in the console under Platform Health |
| Prometheus | http://localhost:9093 |
| Grafana (dashboard "GridSense platform health") | http://localhost:3001 |

Checks: `scripts/smoke.sh`, `python -m pytest tests/integration`, and `python -m pytest` inside each service folder.
Deploy with rollback to the previous image tag: `scripts/deploy.sh`. Operations (start, health, model rollback,
failed pipeline, drift): `docs/runbook.md`.

## Read in this order
1. `docs/GridSense_Capstone_Project_Brief.pdf` : the full brief (architecture, flows, algorithms, standards, evaluation).
2. The `README.md` inside the folder you own (see the table below).
3. `contracts/` : the shared tables, conventions and starter API specifications every squad must respect.
4. `data/README.md` and `data/DATA_CARD.md` : what data you have and what it is not.

## Who owns what
| Area | Concept | Works in | Brief section |
|---|---|---|---|
| Platform and MLOps | Data engineering, MLOps, DevOps | `services/platform/`, `infra/`, `contracts/`, `tests/integration/` | 8.1 |
| Anomaly detection | Machine learning | `services/anomaly/` | 8.2 |
| Load forecasting | Deep learning | `services/forecast/` | 8.3 |
| Knowledge | RAG | `services/knowledge/` | 8.4 |
| Operations agent | Agentic AI | `services/agent/` | 8.5 |
| Console | React frontend and API integration | `console/` | 7 |

Each folder's `README.md` says what already runs, what to build next, and what the rest of the system needs from it.
Using Claude Code or another assistant? Point it at `CLAUDE.md` and the README of the folder you work in.

## How we work
1. Clone, then `cp .env.example .env` and fill in the passwords (any values work locally).
2. Branch from `main`: `<yourname>-<feature>`, for example `alex-lstm-forecast`. One person, one branch.
3. Commit often. Open a pull request into `main`; CI (lint, your service's tests, contract test, full-stack
   scenarios) must pass, then it is reviewed and merged. Pull `main` into your branch before opening the PR.
4. Stay inside your folder. A change to `contracts/`, `infra/` or another service's folder is agreed first.
5. Never commit `.env`, data you generated, model files or notebooks' outputs; MLflow stores models.

**Deadline:** every part merged by **Monday 7 December 2026**, so integration and rehearsal can follow before the
demo on Wednesday 9 December.

## Folder map
```
contracts/          shared tables, conventions, starter OpenAPI specs
data/               raw data and documents supplied by the programme (read only)
services/<name>/    one FastAPI service per squad (you create the code)
console/            one React application, one panel per squad
infra/              Docker Compose, gateway and CI/CD (Platform builds it)
tests/integration/  end-to-end scenarios the whole system must pass
docs/               brief, templates for decisions, model cards, runbooks
```

## Rules that apply to everyone
- FastAPI for every service, React with TypeScript for the console, PostgreSQL as the shared store, Docker and Compose, GitHub with pull requests.
- Work on branches. Reach `main` only through reviewed pull requests with passing checks.
- Never commit secrets. Copy `.env.example` to `.env` and keep `.env` out of git.
- Services talk to each other only through their documented APIs and the shared tables.
- Nothing in `data/` is edited in place. Cleaned data is produced by the pipeline, not by hand.
- Every squad documents its decisions (templates in `docs/`).

## What is already provided
A running MVP of the whole system: the stack in `infra/` (Postgres, MLflow, Azurite blob storage for the raw CSVs,
five FastAPI services, nightly scheduler, nginx gateway with the React console, Prometheus and Grafana), the data
pipeline, baseline models for anomaly and forecast registered in MLflow with a model gate, a starter RAG pipeline
and agent, CI in `.github/workflows/`, and the runbook in `docs/runbook.md`. Improve your part inside these
boundaries rather than starting over.
