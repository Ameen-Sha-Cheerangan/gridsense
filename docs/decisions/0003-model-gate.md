# Decision record 0003: model gate and rollback

**Squad / author:** Platform  
**Status:** accepted

## Context
The brief (Figure 6) asks that a retrained model replaces the served one only when it is better, and that a bad
release can be undone in one step. Anomaly and Forecast retrain nightly.

## Decision
- Every model is registered in MLflow. The served version carries the alias **champion**; a newly trained version
  gets **challenger** (the very first version becomes champion directly).
- The gate (`services/platform/app/services/model_gate.py`) compares one metric logged on each version's run:

| Model | Metric | Better is | Margin δ | Promote when |
|---|---|---|---|---|
| load-forecaster | backtest WAPE | lower | 2% | challenger ≤ (1 − δ) × champion |
| anomaly-detector | out-of-fold PR-AUC of the blend | higher | 0 | challenger ≥ (1 + δ) × champion |

  A tie never promotes: the challenger must also be strictly better.
- Beating the champion is one of five checks; **all** must pass (the brief's conditions, written as code):

| Check | Evidence on the challenger's MLflow run | Fails when |
|---|---|---|
| lineage_recorded | tags `git_sha`, `data_version` (newest successful pipeline run), `holdout_version` | any tag missing |
| sanity | metric `sanity_passed` = 1, details in tag `sanity_checks` | shape, missing values, negative load, no-history feeder, top-k overlap… |
| budget | forecast `predict_ms` ≤ 250, `model_bytes` ≤ 2 MB; anomaly `score_seconds` ≤ 900, `model_bytes` ≤ 5 MB | over budget or not measured |
| same_holdout | tag `holdout_version` equals the champion's | holdout changed |
| beats_champion | the table above | not better by the margin |

- **Fixed, versioned holdouts.** Forecast: the 4 × 7-day rolling-origin window ending 2024-09-30 23:00 IST
  (`load-holdout-v1`), pinned so new data does not move it. Anomaly: inspection labels on or before 2024-09-30
  (`anomaly-holdout-v1`); later labels are used for training only. Changing a holdout means a new version string;
  then the two numbers are not comparable and the decision is **needs_reevaluation**: the champion stays and the
  challenger keeps its alias. An admin settles it with `POST …/gate?accept_new_holdout=true` (console: "Accept the
  new holdout"): the challenger is promoted only if lineage, sanity and budget pass, and the release row records
  who accepted it. This also covers the first models registered before holdouts were versioned.
- Every decision (promote, reject, needs_reevaluation, rollback) is a row in the `model_releases` table
  (who, when, from/to version, the checks) and in `audit_log`. `GET /api/v1/platform/releases` lists them.
- After a promote or rollback the platform calls the owning service's `POST /api/v1/model/reload` and then its
  `/ready`, so the new champion is served at once instead of after the cache expires.
- On promotion the old champion is appended to the `champion_history` tag of the registered model. Rejected or
  promoted, the challenger alias is removed.
- **Rollback** moves `champion` back to the last entry of `champion_history`. Services read the champion alias
  (forecast loads its weights; anomaly serves the newest scores written by the champion version), so a rollback
  changes what users see within the 5-minute cache.
- Runs: the scheduler (`python -m pipeline.scheduler`) runs at 02:00 IST: pipeline (retried with backoff) →
  live error scoring → monitoring → per model, score with the champion, or retrain → gate when monitoring raises
  a trigger (decision record 0004). It never retrains or scores after a failed load, and it gates through the
  platform API so the release is recorded and the service reloaded. An admin can also call `POST /api/v1/platform/models/{name}/gate` and `/rollback`;
  both are written to `audit_log`.

## Checked live (4 December 2026)
Forecast challenger with equal WAPE was rejected (needs 2% better); anomaly challenger was promoted and then rolled
back to v1, and the anomaly list switched back to v1's scores.
