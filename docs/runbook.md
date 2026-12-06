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
| Train a model offline and bring it in (export, Colab, import, gate) | [Train a model offline](#train-a-model-offline-anomaly) |
| Upload a new or corrected raw CSV | console → Platform Health → Raw data files, or `curl -X POST localhost:8080/api/v1/platform/raw-files -H "Authorization: Bearer $TOKEN" -F file=@meters.csv` (add `-F name=meter_readings/2024-10.csv.gz` for a monthly file) |
| Add or update a procedure document (PDF) | `curl -X POST localhost:8080/api/v1/documents -H "Authorization: Bearer $ADMIN_TOKEN" -F file=@SOP-07_storm_response_v1.0.pdf -F title="Storm Response" -F version=1.0`: indexed at once, kept in Postgres (`knowledge_documents`) across restarts. A new current version of a document retires the older one from answers. Check: `GET /api/v1/documents` |
| Switch the knowledge service's language model or provider | set `LLM_MODEL` (and `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_API_KEY` for another provider) in `.env`, then `docker compose up -d knowledge-api` (a restart does not reread `.env`); empty `LLM_API_KEY` to answer by quoting only. Check `/model-info` (`llm`), then rerun `python -m eval.run_eval ../../data/raw/documents --live` in `services/knowledge` and compare with decision record 0012 |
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
| knowledge-api `/ready` 503 with `"index": "building"` or `"loading_uploads"` | the index is being built after a start (seconds), or the uploaded documents wait for the database | wait; if it stays, `docker compose logs knowledge-api` ("uploaded documents not loaded yet": [Database down](#service-down)) |
| knowledge-api `/ready` 503 with `"index": "failed"` | a shipped PDF in `data/raw/documents` could not be read | `docker compose logs knowledge-api \| grep "index build failed"`, remove or replace the file, `docker compose restart knowledge-api` |
| Knowledge answers say "Language model unavailable (...): this answer quotes the best matching passage" | no `LLM_API_KEY` in `.env`, or the provider timed out, rate limited (429) or failed; answers quote until it is back | `docker compose exec knowledge-api python -c "import urllib.request as u; print(u.urlopen('http://localhost:8000/model-info').read())"`: `llm.configured`, `llm.cooling_down_s`, `llm.last_failure`. A cooldown ends by itself (15 s, or the provider's `Retry-After`). Daily free-tier quota: wait, or set another key or model |
| Triage or approve answers 429 `rate_limited` | that user sent more than 10 triages (or 30 approvals) in the last minute (decision record 0015); other users are not affected | wait the seconds in `Retry-After`. A stuck client or script: find the user with `docker compose exec db psql -U postgres -d gridsense -c "SELECT actor, count(*) FROM audit_log WHERE action = 'triage' AND ts > now() - interval '5 minutes' GROUP BY actor"`. To change the limits, set `RATE_LIMIT_TRIAGE_PER_MIN` or `RATE_LIMIT_APPROVE_PER_MIN` in `.env` and `docker compose up -d agent-api`; a restart also resets every count |
| `migrate` exited with an error | a migration failed, or an applied file was edited | [Migration failed](#migration-failed) |

## Service down
1. `docker compose ps`: which container is not healthy?
2. `docker compose logs --tail 100 <service>`.
3. `docker compose up -d <service>`; if it was rebuilt, also `docker compose restart gateway` (nginx keeps the old address otherwise).
4. Still failing after a deploy → roll back the deploy: `scripts/deploy.sh` restarts the previous image tag on failure; by hand: `GIT_SHA=<previous sha> docker compose up -d --no-build`.

**Database down** (`docker compose ps` shows `db` stopped or unhealthy): start it with `docker compose start db`.
Meanwhile the agent still takes complaints: triage answers 202 with an escalated run, kept until the database is
back and then stored (`services/agent/README.md`). After `docker compose start db` (or a restart), every service's
pool checks each connection before handing it out and replaces the ones that died, so the first request works
(checked 6 Dec: `/ready` 200 on all five services straight after `docker compose restart db`; 503 before the check).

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
   the current data, import it as challenger, then gate it (console → Models → Gate): see
   [Train a model offline](#train-a-model-offline-anomaly). The gate keeps the champion unless the new model beats it
   on the fixed holdout by the margin.
3. Until then the champion keeps serving; nightly scoring continues.

## Train a model offline (anomaly)
Why and what is checked: `docs/decisions/0005-models-trained-offline.md`. Nothing here trains inside the stack. The
commands work in PowerShell and bash from the repository root; `offline/` is ignored by git.

1. **Export** a snapshot of the current data (under a minute; reads only):
   `docker compose exec anomaly-api python -m app.offline.export --out /tmp/offline`.
   The output gives `snapshot_id`, row counts and the copy command,
   `docker compose cp anomaly-api:/tmp/offline/<snapshot_id>/. ./offline/<snapshot_id>` (create `offline/` in the
   repository root once). Keep the `/.`: it copies the folder's contents, so the files land in the same place
   whether or not the target exists. The same data gives the same `snapshot_id`.
2. **Upload** the folder `offline/<snapshot_id>` to Google Drive as `MyDrive/gridsense/<snapshot_id>` (about 3 MB:
   Parquet tables, `manifest.json`, the pipeline code, `requirements-train.txt`, `README.txt`). First turn off Drive →
   Settings → "Convert uploads to Google Docs editor format": otherwise the `.txt` files become `.gdoc` stubs and the
   pip cell finds no `requirements-train.txt`.
3. **Train in Colab** (new notebook, CPU runtime is enough; training and the holdout evaluation take a few minutes). One cell each:
   ```python
   from google.colab import drive; drive.mount('/content/drive')
   SNAP = '/content/drive/MyDrive/gridsense/<snapshot_id>'
   !pip install -q -r "$SNAP/requirements-train.txt"
   !cd "$SNAP/code" && python -B -m app.offline.train --snapshot "$SNAP" --out /content/drive/MyDrive/gridsense/models
   ```
   The last cell prints `model_folder`, `blend_pr_auc` against `baseline_pr_auc`, `sanity_passed` and `model_bytes`.
   "training failed: scikit-learn … differs" means the pip cell failed or was skipped. pip's dependency warnings
   about `google-colab` or `numba`, and pandas' warning about `bottleneck`, are harmless: the training runs in its own
   process. Do not restart the session. No token, no repository clone. Do not commit the notebook or its outputs.
   On a laptop instead: `pip install -r offline/<snapshot_id>/requirements-train.txt`, then from
   `offline/<snapshot_id>/code`: `python -B -m app.offline.train --snapshot .. --out ../../models`.
4. **Download** `MyDrive/gridsense/models/<model_id>` (Drive gives a zip; unzip it) to `offline/models/<model_id>`
   (`model.joblib` and `metadata.json`).
5. **Import** as challenger (re-scored here on the fixed holdout, nothing fitted; about 1 minute):
   `docker compose cp ./offline/models/<model_id>/. anomaly-api:/tmp/<model_id>`, then
   `docker compose exec anomaly-api python -m app.offline.import_model /tmp/<model_id> --by <your login>`.
   Check `reproduced: true` (the stack got the same `blend_pr_auc` as Colab) and `sanity_passed: true`. "import
   refused, nothing registered" names the failed check: damaged file, other scikit-learn, other pipeline code, or
   labels that changed since the export (export and train again).
6. **Gate**: console → Platform Health → Models → Gate, or
   `curl -X POST localhost:8080/api/v1/platform/models/anomaly-detector/gate -H "Authorization: Bearer $TOKEN"`.
   `promote` serves the imported model at once (its ranked list was written at import); `reject` says which check
   failed.
7. **Roll back** if needed: [Roll back a model](#roll-back-a-model).
8. **Check**: Platform Health → Release history (or `GET /api/v1/platform/releases`) shows `register` (the import),
   then `promote` or `reject`, then `rollback`. MLflow → run `imported-<model_id>` holds the evidence, the lineage
   tags and both files. The Anomaly Inbox shows `anomaly-detector-v<N>`.

## Migration failed
1. `docker compose logs migrate`.
2. "checksum changed": an applied file in `infra/db/migrations` was edited. Revert the edit and put the change in
   a new numbered file.
3. SQL error: fix the new file and `docker compose up -d` again (each file runs in its own transaction; nothing
   half-applied is kept).

## Escalation
Platform owner first; the owning squad for a single model or service (anomaly, forecast, knowledge, agent).
