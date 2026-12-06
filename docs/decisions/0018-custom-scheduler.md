# Decision record 0018: a small scheduler instead of Airflow

**Squad / author:** Platform  
**Status:** accepted

## Context
Brief Figures 2 and 6 ask for an orchestrated, retried pipeline and a nightly model cycle, and brief 3.3 leaves the
orchestrator free with a written reason. The nightly work is one fixed chain of four steps: pipeline (validate,
quarantine, load), forecast errors, monitoring, scoring with each champion. On a fresh stack the same chain must run
once at start, so that `docker compose up` shows data without anyone running a job. Nothing in the chain trains
(decision record 0005).

## Options considered
1. **Apache Airflow.** The usual choice, with a UI, run history and per-task retries. It brings its own webserver,
   scheduler and metadata database, several more containers and a second set of credentials, for one chain of four
   steps with no branching beyond "stop if the load failed".
2. **Prefect or Dagster.** Lighter than Airflow, but still a server or a cloud account, and a framework to learn for
   the same four steps.
3. **Cron in a container.** Starts the chain, but retries, the first-start check and "stop on a failed load" would
   be shell code with no tests.
4. **A Python loop in the platform image** (`services/platform/pipeline/scheduler.py`, 234 lines). **Chosen.**

## Decision
One long-running `scheduler` container from the platform image, with no extra dependency:
- sleeps until `SCHEDULE_HOUR` (02:00 IST), then runs the chain; `--once` runs it now (demo, runbook);
- **first start:** when no pipeline run has succeeded, or a model has no champion, it runs the chain at once;
- **retries:** the pipeline is idempotent, so it is retried up to 3 times (`PIPELINE_ATTEMPTS`) with backoff 60 s,
  then 120 s (`PIPELINE_BACKOFF_S`); a failed load stops the night (never score on stale data); one model's failure
  does not stop the other;
- **visibility:** run status in the `pipeline_runs` table, the `PipelineFailed` alert in Prometheus, Platform Health
  in the console;
- `RETRAIN_POLICY` defaults to `off`: a trigger is only reported as "retrain needed".

Checked by 16 tests in `services/platform/tests/test_scheduler.py` (time until the next run, retry and give up, a
failed load skips everything, the retrain policy never trains by default, the first-start cases).

## Consequences
- One container, tested like the rest of the code, and readable in one file.
- No DAG UI, no backfill and no per-step run history beyond the `pipeline_runs` table, the logs and the alerts.
- One scheduler process: two would run the chain twice. The pipeline being idempotent makes that wasteful, not
  harmful.
- Revisit if the chain grows branches, several schedules or many data sources, or needs backfills: then Airflow or
  Dagster earns its weight.
