# services/forecast: Forecasting squad

**Concept:** Deep learning (time series)  
**Brief section:** 8.3

## Mission
Predict each feeder's load for every hour of the next day, and show honestly how it compares with simpler alternatives.

## Data you use
Cleaned `clean_load`, `weather`, `holidays`, `outage_events`. Until then, explore `data/raw/`.

## Endpoints you must expose
(Starter specification: `contracts/api/forecast.yaml`. Every service also exposes `/health`, `/ready` and `/model-info`.)
- `GET /api/v1/forecast/{feeder_id}?horizon=24`
- `GET /api/v1/forecast/summary`
- `GET /api/v1/forecast/{feeder_id}/accuracy?window`

## What you build
- Baselines (naive and a simple regression) on the same test
- A deep sequence model with documented windowing, scaling and split
- Rolling-origin evaluation and written error analysis by hour, weekday, holiday and feeder
- Scheduled forecast job writing `forecasts` with the model version
- Model card, retraining rule
- Forecast Explorer panel in `console/src/features/forecast/`

## Your choices (justify each in a decision record)
Architecture, window length, features, loss, training settings.

## What you must not do
- Fit scalers on anything but training data
- Shuffle time series data across the split
- Ignore how outages and gaps appear in the history

## Standards that apply
Section 6 (FastAPI) and Section 7 (React) of the brief. Definition of done: Section 9.3. Evaluation criteria: Section 11.

## Suggested layout
```
services/forecast/
  app/ (main.py, api/v1/, schemas/, services/, repositories/, core/)
  tests/
  Dockerfile
  pyproject.toml
  README.md   (replace this file with your own once you start)
```


## Current state (updated 5 December 2026)
**Area:** deep learning. **Data:** cleaned `clean_load`, `weather`, `holidays`,
`outage_events`, and `feeders` (zone and `rated_kw`), loaded by the pipeline.

**What already runs (the baseline a deep model must beat):** one ridge regression for all feeders on lags
(24, 48, 168, 336 h, all known a day ahead), the mean of the same hour over the last 7 days, the temperature 24 h
earlier, hour of day, weekday and holiday, with load scaled per feeder. Rolling-origin backtest (4 weekly origins, refit at each). Writes the next 24 hours per feeder to
`forecasts`; `/forecast` flags `data_stale` when a feeder is over 6 hours behind. Code: `app/model/ridge.py`,
`app/model/data.py`, `app/batch.py`, `app/api/v1/routes.py`.

**Measured on the fixed holdout:** WAPE **5.4%**, against 7.2% for the same hour last week and 11.3% for the same
hour yesterday. To be promoted, a new model needs a WAPE at least 2% lower (relative) than the champion's.

**To build next:** the deep sequence model (LSTM, GRU, TCN or similar) with documented windows, scaling fitted on
training data only, and outages handled in the history; evaluation on the same rolling-origin holdout; error
analysis by hour, weekday, holiday and feeder; the model card. Save the model as an MLflow artifact and change
`load_champion()` in `app/batch.py` to load it (today it reads the ridge weights from `model/model.json`). Train it
in the batch job, not in the API: services only load the champion, so they start in seconds.

### What the platform needs from your model (do not break these)
The nightly scheduler retrains your model only when monitoring raises a trigger, then the **model gate** decides
whether it replaces the one being served (`docs/decisions/0003-model-gate.md`). Your batch job (`app/batch.py`)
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
  `docker compose up -d --build`, then `docker compose run --rm pipeline` once to load the data.
- Keep the response shapes in `contracts/api/forecast.yaml`; `tests/test_contract.py` fails if they drift. Need a change?
  Agree it with Platform and the console first.
- Bump `MODEL_VERSION` in `infra/docker-compose.yml` when the model, index or prompt changes.
- Write your choices down in `docs/decisions/` (template in `docs/templates/`), plus a model card for a model.
