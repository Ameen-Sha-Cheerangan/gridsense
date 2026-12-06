# Decision record 0003: model gate and rollback

**Squad / author:** Platform  
**Status:** accepted

## Context
The brief (Figure 6) asks that a retrained model replaces the served one only when it is better, and that a bad
release can be undone in one step. Training the models is slow, so they are trained offline (Google Colab or a
stronger machine), imported and reused; `docker compose up`, the scheduler and CI never train (5 December 2026).
The gate is how an imported model replaces the served one; the export, offline training and import are decision
record 0005.

## Decision
- Every model is registered in MLflow. The served version carries the alias **champion**; a newly trained version
  gets **challenger** (the very first version becomes champion directly).
- **Stand-in champions.** When a model has no champion, its service's score-only run (started by the scheduler at
  first start and every night) registers a **stand-in that needs no training** and serves it:

| Model | Stand-in | Code | Gate metric it records on the fixed holdout |
|---|---|---|---|
| load-forecaster | seasonal naive: the load of the same hour one week earlier | `services/forecast/app/model/standin.py` | `wape` over the same 4 × 7 days as the ridge backtest, nothing fitted (equals a trained run's `seasonal_naive_7d_wape`) |
| anomaly-detector | peer-distance rule: percentile rank of max(0, −peer_z) + 4 × zero_share, peers = same category | `services/anomaly/app/model/pipeline.py` (`run_standin`) | PR-AUC on the `anomaly-holdout-v1` labels, features as of each inspection date, logged under the gate's metric name `blend_pr_auc` (equals a trained run's `baseline_pr_auc`) |

  The stand-in's MLflow run (named `standin-…`, tags `standin=true`, `trained=false`) carries the same evidence as a
  trained model's: the gate metric, `sanity_passed` with `sanity_checks`, the cost metrics (`predict_ms` or
  `score_seconds`, `model_bytes`), and the lineage tags `git_sha`, `data_version`, `holdout_version`. Its registered
  version is tagged `standin=true`. So an imported model is gated against a real number: it must beat the baseline
  by the margin, exactly as it would have to beat a trained champion. A stand-in is only registered when there is no
  champion; it never replaces one. While a stand-in is champion, monitoring reports "retrain needed" (0004) and
  Platform Health labels the version "stand-in, not trained".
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
  (who, when, from/to version, the checks) and in `audit_log`. Importing an offline-trained model adds a `register`
  row (from = champion, to = the new challenger) with its evidence and lineage (0005). `GET /api/v1/platform/releases` lists them.
- After a promote or rollback the platform calls the owning service's `POST /api/v1/model/reload` and then its
  `/ready`, so the new champion is served at once instead of after the cache expires.
- On promotion the old champion is appended to the `champion_history` tag of the registered model. Rejected or
  promoted, the challenger alias is removed.
- **Rollback** moves `champion` back to the last entry of `champion_history`. Services read the champion alias
  (forecast loads its weights; anomaly serves the newest scores written by the champion version), so a rollback
  changes what users see within the 5-minute cache.
- Runs: the scheduler (`python -m pipeline.scheduler`) loads the data at first start when no pipeline run has
  succeeded, then runs at 02:00 IST: pipeline (retried with backoff) → live error scoring → monitoring → per model,
  score with the champion (registering the stand-in when there is none). With `RETRAIN_POLICY=off`, the default and
  the only value used in the stack and CI, a trigger is reported, never acted on (decision record 0004). It never
  scores after a failed load. A challenger reaches the gate only when someone registers one: for anomaly-detector the import of an
  offline-trained model (`python -m app.offline.import_model`, 0005), which sets the alias challenger and never
  champion; for load-forecaster, until its import exists, `POST /api/v1/forecast/runs?retrain=true` by an admin. An admin
  then calls `POST /api/v1/platform/models/{name}/gate` (or the console button) and `/rollback`; both are written
  to `audit_log`, and the gate goes through the platform API so the release is recorded and the service reloaded.

## Consequences
- A fresh stack (`docker compose down -v`, `up -d --build`) serves both stand-ins after the first start (about the
  pipeline's 4 minutes) and MLflow holds no training run, only the two `standin-…` evaluation runs.
- The anomaly stand-in's PR-AUC sits under the metric name `blend_pr_auc` because the gate compares one named metric;
  the run's `gate_metric_note` parameter says so.
- A trained anomaly champion is applied from its stored `model.joblib` (0005): the nightly run fits nothing, and a
  rollback serves the previous champion's own stored model.

## Checked live (4 December 2026)
Forecast challenger with equal WAPE was rejected (needs 2% better); anomaly challenger was promoted and then rolled
back to v1, and the anomaly list switched back to v1's scores.
