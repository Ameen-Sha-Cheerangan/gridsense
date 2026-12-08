# services/anomaly: anomaly detection (machine learning)

**Concept:** classical machine learning on imbalanced data. **Brief section:** 8.2 (criteria in 11.1).
Ranks meters by how much they deserve an inspection, explains why, and learns from inspection outcomes. Inspection
capacity is limited, so the ranking matters more than a yes/no label.
**Data:** cleaned `meter_readings`, `meters`, `inspection_labels`, `clean_load` and `weather` (with `feeders` for
the feeder-to-zone mapping), loaded by the pipeline.

## How it works
- **Features** (`app/model/pipeline.py`), per meter over a 60-day window: mean use, load factor, night/day ratio,
  zero share, longest zero-day streak, 30-day trend, robust z-score against meters of the same category, change in
  the feeder's unmetered gap. Also correlation of daily use
  with the feeder's daily load (`feeder_corr`) and the slope of daily use on the zone's temperature
  (`temp_sensitivity`, as a share of the meter's mean use per degree).
- **No labels needed:** Isolation Forest per meter category.
- **From labels:** logistic regression with balanced class weights, trained on inspection outcomes.
- **Blend:** the two combined by rank; every flagged meter carries the reasons (features furthest from its peers).
- **Trained offline, never in the stack** (`app/offline/`, decision record 0005): `export.py` writes a snapshot of the
  training tables (Parquet + manifest with `data_version` and checksums); `train.py` runs `pipeline.fit()` on it in
  Colab or on a laptop and writes `model.joblib` + `metadata.json`; `import_model.py` re-scores it here on the fixed
  holdout, fitting nothing, and registers it as challenger for the gate. Steps: `docs/runbook.md`, "Train a model offline".
- **Batch job** (`app/batch.py`, the scheduler's score-only run): applies the champion's stored `model.joblib` (or the
  stand-in rule) to every meter and writes `anomaly_scores` with the model version; it fits nothing. The API only
  reads scores and loads the champion.
- **Feedback:** an inspection outcome becomes a row in `inspection_labels`, used at the next retrain.

### Endpoints (`/api/v1`, role operator)
| Method and path | Purpose |
|---|---|
| `GET /anomalies?feeder_id&top_k&since` | ranked meters with score, rank, reasons, model version |
| `GET /anomalies/{meter_id}` | one meter: history, features, peer comparison |
| `POST /anomalies/{meter_id}/feedback` | `{outcome: confirmed, false_positive, no_issue or access_denied, inspector?, notes?}` |
| `POST /anomalies/runs`, `GET /anomalies/runs/latest` | start a batch run (admin); its status |
| `POST /model/reload` | reload the champion (the platform calls it after a promotion or rollback) |

Contract: `contracts/api/anomaly.yaml`.

## Measured (out of fold, 83 inspected meters, only 10 confirmed)
The imported Colab model (`anomaly-model-c4545890eb-s7-20261206T071545`) on the fixed holdout `anomaly-holdout-v1`:
blend PR-AUC 0.5757 against 0.4258 for the simple reference rule (Isolation Forest alone 0.5353, classifier alone
0.4111); precision@10 0.60 against 0.30. With 10 positives one label moves precision@10 by 0.10, so quote the
range, not one number.

## Check it by hand
Stack running and `TOKEN` set as in the root README.
```bash
curl -s "localhost:8080/api/v1/anomalies?top_k=10" -H "Authorization: Bearer $TOKEN"        # ranked, with reasons
curl -s "localhost:8080/api/v1/anomalies/<meter_id>" -H "Authorization: Bearer $TOKEN"
curl -s -X POST "localhost:8080/api/v1/anomalies/<meter_id>/feedback" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"outcome":"confirmed","inspector":"INS01"}'       # a new label
curl -s -X POST "localhost:8080/api/v1/anomalies/runs?retrain=false" -H "Authorization: Bearer $TOKEN"  # score with the champion (admin)
curl -s localhost:8080/api/v1/anomalies/runs/latest -H "Authorization: Bearer $TOKEN"
```
- **MLflow** (http://localhost:5000): model `anomaly-detector`, its runs with `blend_pr_auc`, `sanity_passed`, cost metrics and lineage tags.
- **Console:** Anomaly Inbox: ranked table, meter detail, reason chips, confirm / false-positive buttons.
- **Tests:** `cd services/anomaly && python -m pytest -q` (59 tests: features, pipeline, sanity checks, stand-in, offline export, training and import, API, contract: endpoints, examples, response bodies and the error envelope).

## What is left (against brief 8.2 and 11.1)
- `feeder_corr` and `temp_sensitivity` are in the feature pipeline (decision record 0024), but not yet in a trained model:
  retrain offline, import and gate (their effect on the holdout is not measured yet).
- Cut-off tied to inspection capacity, stated and justified.
- Evaluation report: split design, Precision@k and Recall@k at capacity, PR-AUC, analysis of false positives.
- Model card and decision records (features, blend weights, threshold).

### What the platform needs from your model (do not break these)
The stack never trains: the scheduler only scores with the champion, and a monitoring trigger is reported as
"retrain needed". On a fresh stack the champion is a stand-in that needs no training (a peer-distance rule, registered by the
score-only run). A model trained offline is imported as challenger (`app/offline/import_model.py`, decision record
0005), then the **model gate** decides whether it replaces the one being served (`docs/decisions/0003-model-gate.md`).
The import (and the admin-only retrain in `app/batch.py`) must keep logging this evidence to MLflow, or the gate
rejects the model:

| Where | Name | What |
|---|---|---|
| Registered model | `anomaly-detector` | the import registers each offline-trained version as challenger, with `model/model.joblib` as its artifact |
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
  `docker compose up -d --build`; the scheduler's first start loads the data and registers the stand-in
  (`docker compose logs -f scheduler | grep -m1 "first start: done"`, about 5 minutes).
- Keep the response shapes in `contracts/api/anomaly.yaml`; the console and the agent depend on them (`tests/test_contract.py` fails on a dropped or renamed endpoint, query parameter or response field). Need a change?
  Agree it with Platform and the console first.
- Bump `MODEL_VERSION` in `infra/docker-compose.yml` when the model, index or prompt changes.
- Write your choices down in `docs/decisions/` (template in `docs/templates/`), plus a model card for a model.
