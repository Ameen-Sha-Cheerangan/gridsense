# services/forecast: load forecasting (deep learning)

**Concept:** deep learning for time series. **Brief section:** 8.3 (criteria in 11.2).
Predicts each feeder's load for every hour of the next day, and shows honestly how it compares with simpler models.
**Data:** cleaned `clean_load`, `weather`, `holidays`, `outage_events`, and `feeders` (zone and `rated_kw`).

## How it works
- **Model today: ridge regression** (`app/model/ridge.py`, `app/model/data.py`), one model for all feeders. Inputs:
  load lags of 24, 48, 168 and 336 hours (all known a day ahead), the mean of the same hour over the last 7 days,
  temperature 24 h earlier, hour of day, weekday, holiday; load scaled per feeder.
- **Evaluation:** rolling-origin backtest, 4 weekly origins, refit at each, on a fixed holdout
  (`load-holdout-v1: 4 x 7 days ending 2024-09-30 23:00 IST`), against same hour yesterday and same hour last week.
- **Batch job** (`app/batch.py`): trains, logs to MLflow, registers `load-forecaster`, writes the next 24 hours per
  feeder to `forecasts` with the model version. The API only reads and loads the champion.
- **Staleness:** `/forecast/{feeder_id}` sets `data_stale` when a feeder's data is more than 6 hours behind.

### Endpoints (`/api/v1`)
| Method and path | Role | Purpose |
|---|---|---|
| `GET /forecast/{feeder_id}?horizon=24` (1 to 168) | operator, planner | hourly forecast, model version, `data_stale`, `last_actual` |
| `GET /forecast/summary` | operator, planner | tomorrow's peak and energy for every feeder |
| `GET /forecast/{feeder_id}/accuracy?window=7d` | operator, planner | errors against actuals and baselines |
| `POST /forecast/runs`, `GET /forecast/runs/latest` | admin | start a batch run; its status |
| `POST /model/reload` | admin | reload the champion (called by the platform after a promotion or rollback) |

Contract: `contracts/api/forecast.yaml`.

## Measured on the fixed holdout
WAPE **5.4%**, against 7.2% for the same hour last week and 11.3% for the same hour yesterday. A new model is
promoted only with a WAPE at least 2% lower (relative) than the champion's.

## Check it by hand
Stack running and `TOKEN` set as in the root README.
```bash
curl -s "localhost:8080/api/v1/forecast/F03?horizon=24" -H "Authorization: Bearer $TOKEN"
curl -s localhost:8080/api/v1/forecast/summary -H "Authorization: Bearer $TOKEN"
curl -s "localhost:8080/api/v1/forecast/F03/accuracy?window=14d" -H "Authorization: Bearer $TOKEN"
curl -s "localhost:8080/api/v1/forecast/F03?horizon=0" -H "Authorization: Bearer $TOKEN"     # 422: horizon validated
curl -s -X POST localhost:8080/api/v1/forecast/runs -H "Authorization: Bearer $TOKEN"        # retrain (admin)
```
- **MLflow:** model `load-forecaster`, runs with `wape`, `sanity_passed`, `predict_ms`, `model_bytes` and lineage tags.
- **Console:** Forecast Explorer: feeder selector, actual against forecast, peak marker, accuracy cards, model version.
- **Tests:** `cd services/forecast && python -m pytest -q` (36 tests: features, backtest, sanity, stand-in, API, contract: endpoints, examples, response bodies and the error envelope).

## What is left (against brief 8.3 and 11.2)
- **The deep sequence model** (LSTM, GRU, TCN or similar) with a feeder embedding: documented windows, scaling
  fitted on training data only, outages handled in the history, early stopping, gradient clipping, fixed seeds,
  every run in MLflow. Evaluate on the same rolling-origin holdout; save it as an MLflow artifact and change
  `load_champion()` in `app/batch.py` to load it (today it reads the ridge weights from `model/model.json`).
  If it does not beat ridge by the margin, ship ridge and say why: the brief counts that as a pass.
- Error analysis by hour, weekday, holiday, temperature band and feeder, with written explanations.
- Which weather is used in training and in production (actual against forecast weather), stated.
- Model card and decision records.

### What the platform needs from your model (do not break these)
The stack never trains: the scheduler only scores with the champion, and a monitoring trigger is reported as
"retrain needed". On a fresh stack the champion is a stand-in that needs no training (seasonal naive, registered by the
score-only run). A model trained offline is registered as challenger, then the **model gate** decides whether it
replaces the one being served (`docs/decisions/0003-model-gate.md`). Your batch job (`app/batch.py`)
must keep logging this evidence to MLflow, or the gate rejects the model:

| Where | Name | What |
|---|---|---|
| Registered model | `load-forecaster` | register each trained version with `register_with_alias()` (first = champion, later = challenger) |
| Metric | `wape` | the gate metric, lower is better, by a 2% margin |
| Metric | `sanity_passed` | 1 if your sanity checks pass (24 hours for every feeder, no missing or negative values, no crash without history) |
| Metrics | `predict_ms`, `model_bytes` | measured cost; budget ≤ 250 ms per feeder and ≤ 2 MB (ask Platform if a deep model needs more) |
| Tags | `git_sha`, `data_version`, `holdout_version` | lineage: `lineage(conn)` gives the first two; keep `holdout_version` = `load-holdout-v1: 4 x 7 days ending 2024-09-30 23:00 IST` |

Score on the **same fixed holdout** (`HOLDOUT_*` in `app/batch.py`). Change it only together with Platform: a new
holdout means the gate cannot compare and an admin has to accept it.
Keep `POST /api/v1/model/reload` working: the platform calls it after a promotion or rollback.

### Working on it
- Branch: `<yourname>-<feature>` (one person, one branch), pull request into `main`; CI must pass.
- Run only your service's tests: `cd services/forecast && python -m pytest -q`. Run the whole stack:
  `docker compose up -d --build`; the scheduler's first start loads the data and registers the stand-in
  (`docker compose logs -f scheduler | grep -m1 "first start: done"`, about 5 minutes).
- Keep the response shapes in `contracts/api/forecast.yaml`; the console and the agent depend on them (`tests/test_contract.py` fails on a dropped or renamed endpoint, query parameter or response field). Need a change?
  Agree it with Platform and the console first.
- Bump `MODEL_VERSION` in `infra/docker-compose.yml` when the model, index or prompt changes.
- Write your choices down in `docs/decisions/` (template in `docs/templates/`), plus a model card for a model.
