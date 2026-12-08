# services/platform: Platform and MLOps

**Concept:** data engineering, MLOps, DevOps. **Brief section:** 8.1 (and 9 for integration).
Everything the other four services stand on: the cleaned data, login and roles, the model lifecycle, monitoring.

## What runs
| Part | Code | What it does |
|---|---|---|
| Raw file store | `pipeline/raw_store.py` | Raw CSVs live in Azurite blob storage (`gridsense-raw/current/`); a replaced file is kept under `history/`; each run writes its manifest (files and checksums), quarantine and report to `gridsense-processed/runs/<run_id>/` |
| Cleaning pipeline | `pipeline/rules.py` (pure rules), `pipeline/run.py` | Extract, validate, quarantine with a reason, load in one transaction, write `docs/data_quality_report.md`. Re-running gives the same counts. Rules and reasons: `docs/decisions/0001-cleaning-rules.md` |
| Schema migrations | `pipeline/migrate.py`, `infra/db/migrations/` | Numbered SQL files applied once each by the `migrate` container before anything else starts |
| Scheduler | `pipeline/scheduler.py` | **First start:** when no pipeline run has succeeded, loads the data at once, then scores both models; a model with no champion gets a stand-in that needs no training (forecast seasonal naive, anomaly peer-distance rule), registered with the gate's evidence. **Nightly, 02:00 IST:** pipeline (3 tries with backoff) → score forecast errors against actuals → monitoring → per model, score with the champion. It never trains: `RETRAIN_POLICY=off` (default) only reports a trigger as "retrain needed"; models are trained offline and imported. Why not Airflow: `docs/decisions/0018-custom-scheduler.md` |
| Error scoring | `pipeline/score_errors.py` | Served forecasts vs actuals once a full IST day has arrived → `forecast_errors` |
| Login and roles | `app/api/v1/auth.py`, `app/core/security.py` | JWT with roles `operator`, `engineer`, `planner`, `admin`; 401 without a token, 403 for the wrong role; every service checks tokens with the same secret |
| Drift and staleness | `app/services/drift.py` | PSI and KS on model inputs, forecast error drift, label drift, per-feeder staleness, and a `retrain` block per model ("retrain needed" and why, including a stand-in champion). Thresholds: `docs/decisions/0004-drift-and-staleness.md` |
| Model gate and rollback | `app/services/model_gate.py` | Promotes a challenger only if lineage is recorded, sanity passes, budgets hold, the holdout is the same and the score beats the champion. Every decision is a row in `model_releases`; the serving service is reloaded and health-checked. Policy: `docs/decisions/0003-model-gate.md` |

### Endpoints (`/api/v1`)
| Method and path | Role | Purpose |
|---|---|---|
| `POST /auth/login`, `GET /auth/me` | any | issue and inspect tokens |
| `GET /platform/pipeline-status` | admin | last runs, row counts, quarantine by reason |
| `GET /platform/drift`, `GET /platform/monitoring` | admin | drift report; everything the scheduler reads, with triggers |
| `GET /platform/services` | admin | health of every service (Platform Health panel) |
| `GET /platform/models`, `GET /platform/releases` | admin | registered models and aliases (`champion_standin` marks a stand-in); history of gate decisions |
| `POST /platform/models/{name}/gate`, `POST /platform/models/{name}/rollback` | admin | gate the challenger; move champion back |
| `GET /platform/raw-files`, `POST /platform/raw-files` | admin | list and upload raw CSVs (50 MB limit) |

Plus `/health`, `/ready`, `/model-info`, `/metrics`. Contract: `contracts/api/platform.yaml`.

## Check it by hand
Stack running and `TOKEN` set as in the root README.
```bash
docker compose logs scheduler | grep "first start"    # after up: "first start: done ok=True"
docker compose run --rm pipeline                     # run twice: the row counts must not change
curl -s localhost:8080/api/v1/platform/pipeline-status -H "Authorization: Bearer $TOKEN"
curl -s localhost:8080/api/v1/platform/monitoring    -H "Authorization: Bearer $TOKEN"   # drift, staleness, triggers
curl -s localhost:8080/api/v1/platform/models        -H "Authorization: Bearer $TOKEN"   # champion per model, stand-in or not
curl -s -X POST localhost:8080/api/v1/platform/models/load-forecaster/gate -H "Authorization: Bearer $TOKEN"
curl -s localhost:8080/api/v1/platform/releases      -H "Authorization: Bearer $TOKEN"   # the decision just made
docker compose exec scheduler python -m pipeline.scheduler --once                       # one nightly cycle
```
- **Roles:** log in as `operator` and call `/platform/models`: expect 403. No token: 401. Both come back as `{code, message, request_id}`.
- **Fresh stack, nothing trained:** `docker compose down -v`, `docker compose up -d --build`, wait for "first start: done" (about 5 minutes), `docker compose restart gateway`. Every panel shows data, both champions are v1 marked "stand-in, not trained", and MLflow (http://localhost:5000) has only the runs `standin-seasonal_naive_7d` and `standin-peer_distance_rule`, tagged `trained=false`.
- **Console:** Platform Health shows services, pipeline runs, quarantine, drift, models (stand-ins labelled), retraining triggers ("retrain needed"), releases, and the gate and rollback buttons.
- **Quarantine:** `docker compose exec db psql -U postgres -d gridsense -c "SELECT reason, count(*) FROM quarantine_rows GROUP BY 1"`.
- **Alerts and dashboard:** http://localhost:9093/alerts (9 rules), Grafana "GridSense platform health" on :3001.
- **Degraded mode:** `docker compose stop forecast-api`; Platform Health marks it down and the console's forecast views show a degraded card; `docker compose start forecast-api` to bring it back.
- **Tests:** `cd services/platform && python -m pytest -q` (87 tests: cleaning rules, migrations, drift kinds, gate, scheduler and first start, stand-in triggers, raw files, API roles and errors, contract: endpoints, examples, response bodies and the error envelope).

## What is left
- Importing models trained offline: an export of the training tables, a training script per model for Colab, and
  an import command that re-scores the model on the fixed holdout before it reaches the gate.
- `.github/CODEOWNERS` (brief 9.2), to be added once all collaborators have joined.
- Alert delivery (Alertmanager to email or chat); alerts are visible in Prometheus and Grafana today.

## Layout
```
app/        FastAPI service: core/ (config, security, errors, logs, MLflow client), api/, schemas/, services/, repositories/
pipeline/   raw_store, rules, run, migrate, scheduler, score_errors (command-line jobs, same image)
tests/      unit, API and contract tests
```
