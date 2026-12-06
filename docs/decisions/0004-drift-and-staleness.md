# Decision record 0004: drift thresholds, staleness and retraining triggers

**Squad / author:** Platform  
**Status:** accepted

## Context
The brief (section 8.1, Figure 6) asks us to watch three kinds of drift and stale data, and to retrain when the
evidence says so rather than on a fixed timer. Training is slow, so models are trained offline (Google Colab or a
stronger machine), imported and reused; the stack never trains (5 December 2026). A trigger therefore says
"retrain needed" to a person; it does not start training. The brief calls its PSI bands rules of thumb to be calibrated, so
the numbers below are ours and are kept in one place: `services/platform/app/services/drift.py`.

## Decision

| What | Detector | Threshold | Why this number |
|---|---|---|---|
| Data drift (inputs) | PSI on 10 reference-quantile bins | < 0.10 stable, 0.10–0.25 moderate, > 0.25 major | brief's bands; moderate is shown, only major triggers |
| Data drift (inputs) | Kolmogorov–Smirnov D | > 0.20 | with ~10⁵ points any gap is "significant", so we use the size of the gap |
| Concept drift (forecast) | recent 7-day WAPE ÷ the 28 days before | > 1.25 | set above normal week-to-week variation; to be checked against the first month of live scores |
| Label drift (anomaly) | confirmed share of inspections, last 60 days vs before | moved > 15 points, ≥ 5 labels each side | fewer labels make the rate noise |
| Stale data | hours a feeder's newest reading is behind the newest feeder | > 6 h | a day-ahead forecast built on data older than 6 h misses the evening peak shape |

- `GET /api/v1/platform/monitoring` returns all of these together with a `retrain` block: per model, whether
  retraining is needed and why, and `standin_champions`. The scheduler reads it every night (with `fresh=true`).
- **Triggers:** load-forecaster on major PSI/KS of its inputs or error drift of the *served* version;
  anomaly-detector on major drift of its inputs or label drift; either when no champion is registered, or when the
  champion is a stand-in that needs no training (decision record 0003).
- **What a trigger does: it marks the model "retrain needed", nothing more.** `RETRAIN_POLICY=off` is the default
  and the value used by the stack and CI. The trigger shows in Platform Health ("retrain needed" with the reasons),
  as the Prometheus gauge `gridsense_retrain_needed` and its alert `RetrainNeeded` (after 1 h), and in the
  scheduler's log and nightly report (`retrain_needed`). The response is the offline path of decision record 0005:
  export a snapshot, train it in Colab or on a stronger machine, import it as challenger (re-scored on the fixed
  holdout in the stack), and let the gate decide. So "retraining trigger demonstrated" means trigger → export →
  offline run → import → gate, each step leaving evidence (MLflow run, `register` and gate rows in `model_releases`).
  Every night, trigger or not, scores with the champion (forecasts and anomaly scores are
  refreshed) and trains nothing; with no champion, the stand-in is registered first.
- `RETRAIN_POLICY=triggered` (train on a trigger) and `always` remain only for a machine that is meant to train;
  neither is set anywhere in this repository. Any other value counts as `off`.
- **Stale feeders:** the forecast response carries `data_stale` and `last_actual`; the console shows a warning.
  The alert `FeederDataStale` fires after 30 minutes.
- **Live errors:** `pipeline/score_errors.py` compares served forecasts with the actuals once a full IST day has
  arrived and writes WAPE/RMSE into `forecast_errors`, so concept drift is measured on unseen data, not only on
  the backtest.

## Alerts (infra/monitoring/alerts.yml)
DriftMajor (PSI > 0.25 for 1 h), ForecastErrorDrift (ratio > 1.25), LabelDrift (|change| > 0.15),
FeederDataStale (> 0 stale feeders for 30 min), RetrainNeeded (a model's trigger has held for 1 h), alongside
ServiceDown, PipelineStale, PipelineFailed and QuarantineHigh.

## Consequences
- An alert is a prompt to look, not an automatic action; nothing in the stack retrains, and only the gate (0003)
  changes what is served. For a drift trigger, export the snapshot after the drift (its `data_version` shows which
  data the new model saw).
- On a fresh stack `RetrainNeeded` fires for both models until trained models are imported: the stand-ins are
  baselines, and the alert says so honestly.
- Thresholds are revisited after the first month of live error scores.
