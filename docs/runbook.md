# Runbook: GridSense platform and models

**Service:** platform-api, scheduler, pipeline, migrate, MLflow, Prometheus/Grafana, gateway  
**Owner:** Platform

All commands run from the repository root. `TOKEN` is an admin token:
```bash
TOKEN=$(curl -s localhost:8080/api/v1/auth/login -H 'content-type: application/json' \
  -d '{"username":"admin","password":"'"$DEMO_PASSWORD"'"}' | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
```

## Start, stop, check
| Task | Command |
|---|---|
| Start everything (runs schema migrations first; on a fresh stack the scheduler loads the data and registers stand-in champions, about 5 minutes) | `docker compose up -d --build`, then `docker compose logs -f scheduler \| grep -m1 "first start: done"` |
| Start from nothing | `docker compose down -v`, `docker compose up -d --build`, wait for "first start: done", `docker compose restart gateway` |
| Load the data again (safe to rerun) | `docker compose run --rm pipeline` |
| Upload a new or corrected raw CSV | console → Platform Health → Raw data files, or `curl -X POST localhost:8080/api/v1/platform/raw-files -H "Authorization: Bearer $TOKEN" -F file=@meters.csv` (add `-F name=meter_readings/2024-10.csv.gz` for a monthly file) |
| List the raw CSVs in storage | `docker compose exec platform-api python -m pipeline.raw_store list` |
| Run the nightly cycle now | `docker compose exec scheduler python -m pipeline.scheduler --once` |
| What the models are and whether they need retraining | console → Platform Health → Models ("stand-in, not trained") and Retraining triggers, or `curl -s localhost:8080/api/v1/platform/monitoring -H "Authorization: Bearer $TOKEN"` (`retrain`, `standin_champions`) |
| Health of every service | console → Platform Health, or `curl -s localhost:8080/api/v1/platform/services -H "Authorization: Bearer $TOKEN"` |
| Smoke test | `scripts/smoke.sh http://localhost:8080` |
| Alerts | Prometheus http://localhost:9093/alerts, Grafana http://localhost:3001 |

## How to tell it is unhealthy
| Alert / symptom | Meaning | Go to |
|---|---|---|
| ServiceDown | a service has not answered `/metrics` for 2 min | [Service down](#service-down) |
| PipelineFailed, PipelineStale (> 26 h) | last load failed, or no successful load since yesterday | [Pipeline failed](#pipeline-failed) |
| QuarantineHigh (> 5%) | a source file is malformed | [Pipeline failed](#pipeline-failed) |
| FeederDataStale | a feeder is > 6 h behind the others; its forecast shows "data stale" | [Stale feeder](#stale-feeder) |
| DriftMajor, ForecastErrorDrift, LabelDrift | inputs, forecast error or inspection outcomes moved | [Drift](#drift) |
| RetrainNeeded | a model's trigger held for 1 h (drift, error, labels, no champion, or a stand-in champion) | [Retrain needed](#retrain-needed) |
| Panels empty after `up` on a fresh stack | the first start is still loading (about 5 minutes) or failed | [First start](#first-start) |
| Console shows "Service unavailable" with a request ID | one backend is down; the other panels still work | search the logs for the request ID |
| `migrate` exited with an error | a migration failed, or an applied file was edited | [Migration failed](#migration-failed) |

## Service down
1. `docker compose ps`: which container is not healthy?
2. `docker compose logs --tail 100 <service>`.
3. `docker compose up -d <service>`; if it was rebuilt, also `docker compose restart gateway` (nginx keeps the old address otherwise).
4. Still failing after a deploy → roll back the deploy: `scripts/deploy.sh` restarts the previous image tag on failure; by hand: `GIT_SHA=<previous sha> docker compose up -d --no-build`.

## Pipeline failed
1. Console → Platform Health → pipeline runs: which step and how many rows were quarantined, by reason.
2. `docs/data_quality_report.md` lists the rejected rows and why.
3. Upload a corrected file (it replaces `gridsense-raw/current/<name>`; the old one is kept under `history/`), then
   `docker compose run --rm pipeline`. Each run's manifest, quarantined rows and report are in
   `gridsense-processed/runs/<run_id>/`. The load is one
   transaction, so a failed run left yesterday's data in place; services kept serving it.
4. The scheduler already retried 3 times with backoff (60 s, 120 s) and skipped scoring.

## First start
1. `docker compose logs scheduler | grep "first start"`: "no successful pipeline run yet; loading the data now",
   then "first start: done ok=True" with the report.
2. `ok=False`: the pipeline failed (see [Pipeline failed](#pipeline-failed)) or a model's scoring run failed
   (`docker compose logs anomaly-api forecast-api`; MLflow must be up). Fix it and `docker compose restart scheduler`:
   the first start runs again because no load succeeded or a model still has no champion. Nothing is trained either way.
3. Panels still empty after "ok=True": `docker compose restart gateway`.

## Roll back a model
A promoted model behaves badly (complaints, error drift):
1. Console → Platform Health → Models → **Roll back**, or
   `curl -X POST localhost:8080/api/v1/platform/models/load-forecaster/rollback -H "Authorization: Bearer $TOKEN"`.
2. The response shows `from_version`, `to_version` and `release.ready` (the service was reloaded and answered `/ready`).
3. Check: Platform Health → Release history has a `rollback` row; the forecast/anomaly panels show the old version.
4. To undo the rollback, register the model again as challenger and gate it; rollback only moves backwards.
5. A stand-in champion (v1 on a fresh stack) has no previous champion: rollback answers "no previous champion recorded".

## Gate decisions
- `reject`: read the check list in the release row; the failed check says why (budget, sanity, margin…).
- `needs_reevaluation`: the holdout version changed, so the numbers are not comparable. Nothing changed in what
  is served and the challenger is kept. If the new holdout is intended, accept it: console → Models → Gate →
  "Accept the new holdout", or `curl -X POST "localhost:8080/api/v1/platform/models/<name>/gate?accept_new_holdout=true" -H "Authorization: Bearer $TOKEN"`.
  The challenger is promoted only if lineage, sanity and budget pass.

## Stale feeder
1. Platform Health → Monitoring → Staleness: which feeder and how many hours behind.
2. Usually a meter-data file for that feeder is missing or quarantined: check the latest pipeline run.
3. The forecast for that feeder still works but is labelled stale; planners should not rely on its evening peak.

## Drift
1. Platform Health → Monitoring: PSI/KS per feature, error-drift ratio, label rates, and the retrain triggers.
2. Nothing retrains automatically: the trigger marks the model "retrain needed" ([Retrain needed](#retrain-needed)).
3. If drift is caused by bad data (a unit change, a broken meter), fix the data, not the model.

## Retrain needed
1. Platform Health → Retraining triggers: the reasons. "The champion is a stand-in…" means no trained model has
   been imported yet; it is expected on a fresh stack.
2. The stack never trains (`RETRAIN_POLICY=off`). Train the model offline (Google Colab or a stronger machine) on
   the current data, import it as challenger, then gate it (console → Models → Gate). The gate keeps the champion
   unless the new model beats it on the fixed holdout by the margin.
3. Until then the champion keeps serving; nightly scoring continues.

## Migration failed
1. `docker compose logs migrate`.
2. "checksum changed": an applied file in `infra/db/migrations` was edited. Revert the edit and put the change in
   a new numbered file.
3. SQL error: fix the new file and `docker compose up -d` again (each file runs in its own transaction; nothing
   half-applied is kept).

## Escalation
Platform owner first; the owning squad for a single model or service (anomaly, forecast, knowledge, agent).
