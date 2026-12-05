"""Live error scoring (brief Figure 6, the learning loop): served forecasts vs the actuals that arrived later.

For every feeder, IST calendar day and model version where the forecasts table has all 24 hours AND clean_load
now has an actual for each of those hours, write WAPE and RMSE into forecast_errors. The batch's backtest rows
use the same table; a live row for the same (feeder, day, version) replaces the backtest one, because what the
model scored on real, unseen data is the better evidence. Concept drift (platform /monitoring) reads this table.

Run:  python -m pipeline.score_errors           (the scheduler runs it right after the pipeline)
Safe to rerun: an upsert on the primary key.
"""
from __future__ import annotations

import json
import logging
import os

import psycopg

log = logging.getLogger("score_errors")

SCORE_SQL = """
WITH f AS (
    SELECT feeder_id, model_version, target_ts, predicted_kw,
           (target_ts AT TIME ZONE 'Asia/Kolkata')::date AS day
    FROM forecasts),
j AS (
    SELECT f.feeder_id, f.model_version, f.day, f.predicted_kw AS p, c.load_kw AS a
    FROM f JOIN clean_load c ON c.feeder_id = f.feeder_id AND c.ts_start = f.target_ts
    WHERE c.load_kw IS NOT NULL),
d AS (
    SELECT feeder_id, day, model_version,
           sum(abs(a - p)) / NULLIF(sum(abs(a)), 0) AS wape,
           sqrt(avg((a - p) ^ 2))                   AS rmse,
           count(*)                                  AS hours
    FROM j GROUP BY feeder_id, day, model_version)
INSERT INTO forecast_errors (feeder_id, day, wape, rmse, model_version)
SELECT feeder_id, day, wape, rmse, model_version FROM d
WHERE hours = %(hours)s AND wape IS NOT NULL
ON CONFLICT (feeder_id, day, model_version) DO UPDATE SET wape = EXCLUDED.wape, rmse = EXCLUDED.rmse
RETURNING model_version
"""


def score(conn, hours: int = 24) -> dict:
    """Upsert one row per complete feeder-day; returns {model_version: rows written}."""
    out: dict[str, int] = {}
    for row in conn.execute(SCORE_SQL, {"hours": hours}).fetchall():
        v = row[0] if not isinstance(row, dict) else row["model_version"]
        out[v] = out.get(v, 0) + 1
    return out


def main() -> dict:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    url = os.environ.get("PIPELINE_DATABASE_URL") or os.environ["DATABASE_URL"]
    with psycopg.connect(url) as conn:
        written = score(conn)
    log.info("live error scoring: %s", json.dumps(written) if written else "no complete feeder-days yet")
    return written


if __name__ == "__main__":
    main()
