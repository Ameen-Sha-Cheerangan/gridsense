# Decision record 0005: models are trained offline, imported and gated

**Squad / author:** Platform  
**Status:** accepted (anomaly-detector; load-forecaster follows the same path later)

## Context
Training is slow and the stack runs on laptops and in CI. Since 5 December 2026 `docker compose up`, the scheduler
and CI never train (0003, 0004): a trigger only says "retrain needed". So a model has to be trained somewhere else and
brought back in a way that keeps the brief's release rules (Figure 6): the same fixed holdout as the champion, sanity
tests, latency and size budgets, recorded lineage, a gate that decides, and a one-step rollback.

## Options considered
1. **Train inside the stack** (`RETRAIN_POLICY=triggered`, or `POST …/runs?retrain=true`). Simple, but slow on a
   laptop, breaks CI's time budget, and is ruled out by the standing rule.
2. **Train in CI.** Free runners are slow, have no GPU, and a training job in the pipeline makes every merge depend
   on it.
3. **Train offline from an exported snapshot, then import as challenger.** The stack only reads data and applies
   models; training runs on Google Colab or a stronger machine. Chosen.

## Decision
The path is **export → train offline → import → gate → (rollback)**. Commands and the Colab cells are in
`docs/runbook.md` ("Train a model offline").

- **Export** (`services/anomaly/app/offline/export.py`, inside the anomaly container): writes
  `anomaly-<data_version>-<content hash>/`. It holds the query results the model is built from
  (`pipeline.SOURCES`: daily meter aggregates of `meter_readings`, `meters`, daily feeder load from `clean_load`,
  `inspection_labels`) as Parquet. `manifest.json` records `data_version` (the newest successful pipeline run),
  `git_sha`, the holdout version, and per table the row count, sha256, columns and source SQL. The folder also
  holds the stack's own `pipeline.py` and `train.py` (with their sha256) and `requirements-train.txt` with the
  image's exact package versions. The content hash is in the name because a console label changes the data
  without a new pipeline run. The snapshot stores query results rather than the 3.9 M hourly rows, so the
  aggregation exists once, in SQL, and Colab needs no copy of it.
- **Train** (`app/offline/train.py`): runs from the snapshot folder alone (no database, MLflow, token or repository
  clone). It checks every file's sha256, requires the stack's scikit-learn version, and requires the snapshot's
  `pipeline.py` to be the running one. Then it fits with `pipeline.fit()`, the same function an in-stack retrain uses,
  with fixed seeds (`--seed`, default 7). It writes `model.joblib` (joblib, compressed) and `metadata.json`
  (checksums, snapshot, code hash, package versions, the holdout metrics as measured there, sanity, timings). The
  artifact holds the per-category Isolation Forests, the final classifier and, for each fold of the fixed holdout, the
  classifier fitted without that fold.
- **Import** (`app/offline/import_model.py`, inside the anomaly container). It refuses, and registers nothing,
  when the file's sha256, the scikit-learn version, the pipeline code or the holdout (meters and outcomes) differ from
  what the model was trained with. Otherwise it **re-scores the model here, fitting nothing**:
  - `blend_pr_auc` on `anomaly-holdout-v1`, each holdout meter scored by the stored fold classifier that never saw its
    label. These are honest out-of-fold numbers, and they must equal the training run's (`reproduced` = 1).
  - `sanity_passed`, `score_seconds` for scoring all meters, and `model_bytes` (the file size).
  - Lineage tags: `git_sha` of the image that re-scored it, `data_version` of the snapshot it was trained on,
    `holdout_version`, snapshot and model ids, the model and pipeline sha256, and where and when it was trained.

  It uploads `model.joblib` and `metadata.json` to the MLflow run, registers a version with the alias
  **challenger only** (never champion, even with no champion), writes the challenger's ranked list to
  `anomaly_scores` (served only after a promotion), and writes a `register` row to `model_releases`.
- **Gate and rollback**: unchanged (0003). The gate compares the imported run's `blend_pr_auc` with the champion's on
  the same holdout; promote, reject and rollback each add a row to `model_releases`.
- **Serving**: the nightly score-only run loads a trained champion's `model.joblib` from MLflow and only applies it
  (features as of the newest day, stored forests and classifier). It no longer refits Isolation Forest on today's
  meters. A trained champion with no stored model (registered before this change) makes the run fail with a
  message to import a model or roll back.
- The admin-only `POST /api/v1/anomalies/runs?retrain=true` stays for development: it uses the same `fit()` and stores
  the same artifact. Nothing in the stack or CI calls it.

## Consequences
- The chain export → train → import → gate is traceable from the `register` row and the MLflow run alone: snapshot
  id, data version, model sha256, pipeline sha256 and both metric values (offline and re-scored).
- A Colab run cannot inflate its own number: the gate reads the value re-scored in the stack, and the import refuses
  a model whose holdout or code differs.
- `model.joblib` is a pickle, and loading a pickle runs code. Import only artifacts trained from this project's
  snapshots. The sha256 check catches damage in transfer, not a deliberately altered file with a matching
  `metadata.json`.
- scikit-learn is pinned across the stack and Colab (`requirements-train.txt`). Upgrading it in the image means
  re-exporting and retraining, since the import refuses a model written by another version.
- The imported Isolation Forests are fitted on the meters as of the snapshot. A meter category the model never saw
  scores NaN and fails the sanity check, so new categories need a new offline run.
- Size: 300 trees × 3 categories plus the fold classifiers are about 1.6 MB compressed (budget 5 MB). Uncompressed
  they would be about 8 MB.
- The anomaly image gains `pyarrow` for the export.
- Revisit when the deep forecast model (B1) is imported the same way (A18), or if pickles are replaced by a
  safer format.
