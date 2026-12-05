# services/anomaly: Anomaly Intelligence squad

**Concept:** Machine learning  
**Brief section:** 8.2

## Mission
Rank meters by how much they deserve a human inspection, explain why, and learn from inspection outcomes. Inspection capacity is limited, so the ranking matters more than a yes/no label.

## Data you use
Cleaned `meter_readings`, `meters`, `clean_load`, `weather`, `inspection_labels` (loaded by Platform). Until then, explore `data/raw/`.

## Endpoints you must expose
(Starter specification: `contracts/api/anomaly.yaml`. Every service also exposes `/health`, `/ready` and `/model-info`.)
- `GET /api/v1/anomalies?feeder_id&top_k&since`
- `GET /api/v1/anomalies/{meter_id}`
- `POST /api/v1/anomalies/{meter_id}/feedback`

## What you build
- Feature pipeline with documented definitions
- At least one detector that needs no labels and one model that learns from inspection outcomes, compared against a simple reference rule
- Blending, ranking and a cut-off tied to inspection capacity
- Reasons shown with every flagged meter
- Scoring job and retraining rule
- Evaluation report, model card
- Anomaly Inbox panel in `console/src/features/anomalies/`

## Your choices (justify each in a decision record)
Every modelling method, feature, blend and threshold. Nothing is prescribed.

## What you must not do
- Use accuracy as the headline metric
- Split randomly (split by time and by meter)
- Treat 'unusual' as proof of theft

## Standards that apply
Section 6 (FastAPI) and Section 7 (React) of the brief. Definition of done: Section 9.3. Evaluation criteria: Section 11.

## Suggested layout
```
services/anomaly/
  app/ (main.py, api/v1/, schemas/, services/, repositories/, core/)
  tests/
  Dockerfile
  pyproject.toml
  README.md   (replace this file with your own once you start)
```


## Current state (updated 5 December 2026)
**Area:** machine learning. **Data:** cleaned `meter_readings`, `meters`, `inspection_labels`,
`clean_load` and `weather` (with `feeders` for the feeder-to-zone mapping), loaded by the pipeline.

**What already runs:** daily features per meter over a 60-day window (mean use, load factor, night/day ratio, zero
share, zero-day streak, 30-day trend, robust z-score against meters of the same category, change in the feeder's
unmetered gap); Isolation Forest per category (no labels); a balanced logistic regression on inspection outcomes;
the two blended by rank; reasons for every flagged meter; feedback writes `inspection_labels`. Code:
`app/model/pipeline.py` (model), `app/batch.py` (training, MLflow, scoring job), `app/api/v1/routes.py` (API).

**Measured (out of fold, 83 inspected meters, only 10 confirmed):** precision@10 0.60 against 0.30 for the simple
reference rule; PR-AUC 0.56 against 0.43.

**To improve next:** feature engineering (weather-adjusted use, feeder load context), the blend and the cut-off
tied to inspection capacity, an honest evaluation report given only 10 positives, the model card, and the Anomaly
Inbox panel (`console/src/features/anomalies/`).

### What the platform needs from your model (do not break these)
The nightly scheduler retrains your model only when monitoring raises a trigger, then the **model gate** decides
whether it replaces the one being served (`docs/decisions/0003-model-gate.md`). Your batch job (`app/batch.py`)
must keep logging this evidence to MLflow, or the gate rejects the model:

| Where | Name | What |
|---|---|---|
| Registered model | `anomaly-detector` | register each trained version with `register_with_alias()` (first = champion, later = challenger) |
| Metric | `blend_pr_auc` | the gate metric, higher is better |
| Metric | `sanity_passed` | 1 if your sanity checks pass (one row per meter, scores finite in 0 to 1, ranks 1..n, not constant) |
| Metrics | `score_seconds`, `model_bytes` | measured cost; budget ≤ 900 s and ≤ 5 MB |
| Tags | `git_sha`, `data_version`, `holdout_version` | lineage: `lineage(conn)` gives the first two; keep `holdout_version` = `anomaly-holdout-v1: labels inspected on or before 2024-09-30` |

Score on the **same fixed holdout** (`HOLDOUT_*` in `app/model/pipeline.py`). Change it only together with Platform: a new
holdout means the gate cannot compare and an admin has to accept it.
Keep `POST /api/v1/model/reload` working: the platform calls it after a promotion or rollback.

### Working on it
- Branch: `<yourname>-<feature>` (one person, one branch), pull request into `main`; CI must pass.
- Run only your service's tests: `cd services/anomaly && python -m pytest -q`. Run the whole stack:
  `docker compose up -d --build`, then `docker compose run --rm pipeline` once to load the data.
- Keep the response shapes in `contracts/api/anomaly.yaml`; `tests/test_contract.py` fails if they drift. Need a change?
  Agree it with Platform and the console first.
- Bump `MODEL_VERSION` in `infra/docker-compose.yml` when the model, index or prompt changes.
- Write your choices down in `docs/decisions/` (template in `docs/templates/`), plus a model card for a model.
