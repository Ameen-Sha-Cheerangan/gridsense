"""All SQL the platform API runs. Easy to replace with a fake in tests."""
from datetime import datetime

import numpy as np

# Columns drift may read. Table and column names are never taken from user input.
DRIFT_SOURCES = {
    ("clean_load", "load_kw"): True,      # True = skip interpolated rows
    ("meter_readings", "kwh"): True,
    ("weather", "temp_c"): False,
    ("weather", "humidity_pct"): False,
}


def latest_runs(conn, limit: int = 10) -> list[dict]:
    return conn.execute(
        "SELECT run_id, status, started, finished, rows_in, rows_quarantined, detail "
        "FROM pipeline_runs ORDER BY started DESC LIMIT %s", (limit,)).fetchall()


def freshness(conn) -> dict[str, datetime | None]:
    row = conn.execute(
        "SELECT (SELECT max(ts_start) FROM meter_readings) AS meter_readings, "
        "(SELECT max(ts_start) FROM clean_load) AS clean_load, "
        "(SELECT max(ts_start) FROM weather) AS weather").fetchone()
    return dict(row)


def sample_values(conn, table: str, column: str, start: datetime, end: datetime, fraction: float = 1.0) -> np.ndarray:
    skip_estimated = DRIFT_SOURCES[(table, column)]
    sql = f"SELECT {column} AS v FROM {table} WHERE ts_start >= %s AND ts_start < %s"
    if skip_estimated:
        sql += " AND NOT is_estimated"
    if fraction < 1.0:
        sql += f" AND random() < {float(fraction)}"
    return np.array([r["v"] for r in conn.execute(sql, (start, end)).fetchall()], dtype=float)


def max_ts(conn, table: str) -> datetime | None:
    if table not in {t for t, _ in DRIFT_SOURCES}:
        raise ValueError(table)
    return conn.execute(f"SELECT max(ts_start) AS m FROM {table}").fetchone()["m"]


def ping(conn) -> bool:
    return conn.execute("SELECT 1 AS ok").fetchone()["ok"] == 1


# ---- monitoring (brief Figure 6: errors, drift, staleness) ----

def error_windows(conn, recent_days: int = 7, reference_days: int = 28) -> list[dict]:
    """Mean daily WAPE per model version: the last `recent_days` scored days vs the `reference_days` before them."""
    return conn.execute("""
        WITH last AS (SELECT model_version, max(day) AS d FROM forecast_errors GROUP BY model_version)
        SELECT e.model_version,
               avg(e.wape) FILTER (WHERE e.day >  l.d - %s)                         AS recent_wape,
               avg(e.wape) FILTER (WHERE e.day <= l.d - %s AND e.day > l.d - %s)    AS reference_wape,
               count(*) FILTER (WHERE e.day > l.d - %s)                             AS recent_days,
               max(e.day) AS last_day
        FROM forecast_errors e JOIN last l USING (model_version)
        GROUP BY e.model_version ORDER BY last_day DESC""",
        (recent_days, recent_days, recent_days + reference_days, recent_days)).fetchall()


def label_windows(conn, recent_days: int = 60) -> dict:
    """Confirmed vs inspected, recent window vs everything earlier (access_denied is not an outcome)."""
    row = conn.execute("""
        WITH l AS (SELECT * FROM inspection_labels WHERE outcome <> 'access_denied' AND inspected_on IS NOT NULL),
             m AS (SELECT max(inspected_on) AS d FROM l)
        SELECT count(*) FILTER (WHERE l.inspected_on >  m.d - %s AND outcome = 'confirmed') AS rc,
               count(*) FILTER (WHERE l.inspected_on >  m.d - %s)                           AS rn,
               count(*) FILTER (WHERE l.inspected_on <= m.d - %s AND outcome = 'confirmed') AS fc,
               count(*) FILTER (WHERE l.inspected_on <= m.d - %s)                           AS fn,
               max(m.d) AS last_day
        FROM l, m""", (recent_days,) * 4).fetchone()
    return dict(row)


def feeder_last_ts(conn) -> list[dict]:
    """Latest actual reading per feeder, and the latest across all feeders."""
    return conn.execute("""
        SELECT f.feeder_id, max(c.ts_start) AS last_ts, (SELECT max(ts_start) FROM clean_load) AS global_last
        FROM feeders f LEFT JOIN clean_load c ON c.feeder_id = f.feeder_id AND NOT c.is_estimated
        GROUP BY f.feeder_id ORDER BY f.feeder_id""").fetchall()


def releases(conn, limit: int = 20) -> list[dict]:
    return conn.execute("""SELECT model, action, from_version, to_version, decided_by, reason, detail, ts
                           FROM model_releases ORDER BY ts DESC LIMIT %s""", (limit,)).fetchall()


def record_release(conn, model: str, action: str, from_v, to_v, by: str, reason: str, detail: dict):
    import json
    conn.execute("""INSERT INTO model_releases (model, action, from_version, to_version, decided_by, reason, detail)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                 (model, action, from_v, to_v, by, reason, json.dumps(detail, default=str)))
