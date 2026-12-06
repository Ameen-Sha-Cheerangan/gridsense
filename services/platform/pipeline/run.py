"""GridSense ingestion pipeline: extract -> validate -> quarantine -> transform -> load.

Raw CSVs are read from blob storage (gridsense-raw/current/, Azurite locally; see pipeline/raw_store.py), or from
RAW_DATA_DIR when no storage is configured. Every run records which files it read, with checksums, in a manifest
saved next to its quarantine rows and data-quality report (gridsense-processed/runs/<run_id>/).

Run:  python -m pipeline.run            (inside the platform container: docker compose run --rm pipeline)
Safe to retry: derived tables are reloaded in one transaction, and tables that services also write to
(inspection_labels, complaints, crews) are upserted, so a second run never duplicates or deletes them.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import psycopg

from pipeline import raw_store, rules
from pipeline.rules import Quarantine

log = logging.getLogger("pipeline")
REPORT = Path(os.environ.get("REPORT_PATH", "/reports/data_quality_report.md"))
STORE = None                     # opened on first use; tests may set a LocalStore
SOURCES: dict[str, dict] = {}    # name -> {bytes, sha256}: what this run read (the run's manifest)
# Documented supplements shipped with the pipeline, never written into the raw zone (decision record 0014).
SUPPLEMENTS = Path(__file__).resolve().parent / "supplements"


def store():
    global STORE
    if STORE is None:
        STORE = raw_store.open_store()
    return STORE


def read_raw(name: str) -> pd.DataFrame:
    data = store().read(name)
    SOURCES[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    df = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, na_values=[""],
                     compression="gzip" if name.endswith(".gz") else None)
    cols = [df[c].astype("string").fillna("") for c in df.columns]
    raw_line = cols[0]
    for c in cols[1:]:
        raw_line = raw_line + "," + c
    df["_raw"] = raw_line                # original values, kept for quarantine records
    df["_row"] = df.index + 2            # line number in the file, header is line 1
    return df


def read_supplement(name: str) -> pd.DataFrame:
    """A documented supplement (pipeline/supplements/), recorded in the manifest like a raw file, as supplements/<name>."""
    data = (SUPPLEMENTS / name).read_bytes()
    SOURCES[f"supplements/{name}"] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, na_values=[""])


def holidays() -> pd.DataFrame:
    """The raw calendar (January 2023 to September 2024) plus the October to December 2024 supplement, so the
    forecast's holiday feature covers the review period. A date in both keeps the raw row."""
    h = pd.concat([read_raw("holidays.csv")[["date", "name", "note"]], read_supplement("holidays_2024q4.csv")])
    return h.drop_duplicates("date", keep="first").rename(columns={"date": "day"}).reset_index(drop=True)


# ---------------------------------------------------------------- per-file cleaning

def clean_feeders(q: Quarantine) -> pd.DataFrame:
    f = read_raw("feeders.csv")
    f["rated_kw"] = pd.to_numeric(f["rated_kw"], errors="coerce")
    f = q.add(f, f["rated_kw"].isna() | (f["rated_kw"] <= 0), "invalid_rated_kw", "feeders.csv")
    return f[["feeder_id", "zone", "rated_kw", "area_type", "areas"]]


def clean_meters(q: Quarantine, feeders: pd.DataFrame) -> pd.DataFrame:
    m = read_raw("meters.csv")
    m["meter_id"] = rules.normalise_meter_id(m["meter_id"])
    m["sanctioned_kw"] = pd.to_numeric(m["sanctioned_kw"], errors="coerce")
    m = q.add(m, ~m["feeder_id"].isin(feeders["feeder_id"]), "unknown_feeder", "meters.csv")
    m = q.add(m, m["sanctioned_kw"].isna() | (m["sanctioned_kw"] <= 0), "invalid_sanctioned_kw", "meters.csv")
    m, _ = rules.dedupe_keep_latest(m, ["meter_id"])
    return m[["meter_id", "feeder_id", "category", "sanctioned_kw", "install_date", "locality"]]


def clean_meter_readings(q: Quarantine, meters: pd.DataFrame, stats: dict) -> pd.DataFrame:
    parts = []
    for f in store().list("meter_readings/"):
        name = f.name
        d = read_raw(name)
        n_in = len(d)
        d["meter_id"] = rules.normalise_meter_id(d["meter_id"])
        d["ts_start"] = rules.parse_ts(d["reading_ts"])
        d["kwh"] = pd.to_numeric(d["value"], errors="coerce")
        d = q.add(d, d["ts_start"].isna(), "unparseable_timestamp", name)
        d["ts_start"], d["_snapped"] = rules.snap_to_local_hour(d["ts_start"])
        d = q.add(d, ~d["unit"].isin(["kWh", "Wh"]), "unknown_unit", name)
        d.loc[d["unit"] == "Wh", "kwh"] = d["kwh"] / 1000.0
        d = q.add(d, ~d["meter_id"].isin(meters["meter_id"]), "unknown_meter", name)
        d = q.add(d, d["kwh"].isna(), "missing_value", name)
        d = q.add(d, d["kwh"] < 0, "negative_energy", name)
        cap = d["meter_id"].map(meters.set_index("meter_id")["sanctioned_kw"]) * rules.METER_MAX_SANCTIONED_RATIO
        d = q.add(d, d["kwh"] > cap, "above_sanctioned_load", name)
        d["is_estimated"] = d["quality"].fillna("").str.upper().eq("E")
        stats[name] = {"rows_in": n_in, "snapped_to_hour": int(d["_snapped"].sum())}
        parts.append(d[["meter_id", "ts_start", "kwh", "is_estimated", "_snapped"]])

    r = pd.concat(parts, ignore_index=True)
    r, n_dup = rules.prefer_on_hour(r, ["meter_id", "ts_start"])
    r = r.drop(columns="_snapped")
    filled = rules.fill_short_gaps(r, "meter_id", ["kwh"])
    stats["meter_readings"] = {"duplicates_removed": n_dup, **rules.gap_stats(r, filled), "rows_out": len(filled)}
    return filled[["meter_id", "ts_start", "kwh", "is_estimated"]]


def clean_feeder_load(q: Quarantine, feeders: pd.DataFrame, stats: dict) -> pd.DataFrame:
    name = "feeder_load_raw.csv.gz"
    d = read_raw(name)
    n_in = len(d)
    d["ts_start"] = rules.parse_ts(d["timestamp"])
    d["load_kw"] = pd.to_numeric(d["load_kw"], errors="coerce")
    d = q.add(d, d["ts_start"].isna(), "unparseable_timestamp", name)
    d["ts_start"], d["_snapped"] = rules.snap_to_local_hour(d["ts_start"])
    d = q.add(d, ~d["unit"].isin(["kW", "MW"]), "unknown_unit", name)
    d.loc[d["unit"] == "MW", "load_kw"] = d["load_kw"] * 1000.0
    d = q.add(d, ~d["feeder_id"].isin(feeders["feeder_id"]), "unknown_feeder", name)
    d = q.add(d, d["load_kw"].isna(), "missing_value", name)
    d = q.add(d, d["load_kw"] < 0, "negative_load", name)
    cap = d["feeder_id"].map(feeders.set_index("feeder_id")["rated_kw"]) * rules.FEEDER_MAX_RATED_RATIO
    d = q.add(d, d["load_kw"] > cap, "above_rated_load", name)
    d["is_estimated"] = False
    d, n_dup = rules.prefer_on_hour(d[["feeder_id", "ts_start", "load_kw", "is_estimated", "_snapped"]], ["feeder_id", "ts_start"])
    d = d.drop(columns="_snapped")
    filled = rules.fill_short_gaps(d, "feeder_id", ["load_kw"])
    stats[name] = {"rows_in": n_in, "duplicates_removed": n_dup, **rules.gap_stats(d, filled), "rows_out": len(filled)}
    return filled[["feeder_id", "ts_start", "load_kw", "is_estimated"]]


def clean_weather(q: Quarantine, stats: dict) -> pd.DataFrame:
    name = "weather_raw.csv.gz"
    d = read_raw(name)
    n_in = len(d)
    d["ts_start"] = rules.parse_ts(d["timestamp"])
    d["temp_c"] = pd.to_numeric(d["temp"], errors="coerce")
    d["humidity_pct"] = pd.to_numeric(d["humidity_pct"], errors="coerce")
    d = q.add(d, d["ts_start"].isna(), "unparseable_timestamp", name)
    d = q.add(d, ~d["unit"].isin(["C", "F"]), "unknown_unit", name)
    d.loc[d["unit"] == "F", "temp_c"] = (d["temp_c"] - 32.0) * 5.0 / 9.0
    lo, hi = rules.TEMP_RANGE_C
    d = q.add(d, d["temp_c"].isna() | (d["temp_c"] < lo) | (d["temp_c"] > hi), "impossible_temperature", name)
    lo, hi = rules.HUMIDITY_RANGE
    d = q.add(d, d["humidity_pct"].isna() | (d["humidity_pct"] < lo) | (d["humidity_pct"] > hi), "impossible_humidity", name)
    d["is_estimated"] = False
    d, n_dup = rules.dedupe_keep_latest(d[["zone", "ts_start", "temp_c", "humidity_pct", "is_estimated"]], ["zone", "ts_start"])
    filled = rules.fill_short_gaps(d, "zone", ["temp_c", "humidity_pct"])
    stats[name] = {"rows_in": n_in, "duplicates_removed": n_dup, **rules.gap_stats(d, filled), "rows_out": len(filled)}
    return filled[["zone", "ts_start", "temp_c", "humidity_pct"]]


def local_to_utc(s: pd.Series) -> pd.Series:
    """outage_events, complaints: local IST per data/README.md. Values with an offset keep it."""
    return rules.parse_ts(s)


def clean_events(q: Quarantine, feeders: pd.DataFrame, meters: pd.DataFrame) -> dict[str, pd.DataFrame]:
    o = read_raw("outage_events.csv")
    o["start_ts"], o["end_ts"] = local_to_utc(o["start_ts"]), local_to_utc(o["end_ts"])
    o = q.add(o, o["start_ts"].isna(), "unparseable_timestamp", "outage_events.csv")
    o = q.add(o, ~o["feeder_id"].isin(feeders["feeder_id"]), "unknown_feeder", "outage_events.csv")
    o = q.add(o, o["end_ts"].notna() & (o["end_ts"] < o["start_ts"]), "ends_before_start", "outage_events.csv")
    o["planned"] = o["planned"].isin(["1", "true", "True"])

    c = read_raw("complaints.csv")
    c["received_ts"] = local_to_utc(c["received_ts"])
    c = q.add(c, c["received_ts"].isna(), "unparseable_timestamp", "complaints.csv")
    c = q.add(c, c["text"].fillna("").str.strip().eq(""), "empty_text", "complaints.csv")
    c, _ = rules.dedupe_keep_latest(c, ["complaint_id"])

    i = read_raw("inspections.csv")
    i["meter_id"] = rules.normalise_meter_id(i["meter_id"])
    i = q.add(i, ~i["outcome"].isin(["confirmed", "false_positive", "no_issue", "access_denied"]), "invalid_outcome", "inspections.csv")
    i = q.add(i, ~i["meter_id"].isin(meters["meter_id"]), "unknown_meter", "inspections.csv")

    cr = read_raw("crews.csv")
    h = holidays()
    return {
        "outage_events": o[["event_id", "feeder_id", "start_ts", "end_ts", "cause", "planned"]],
        "complaints": c[["complaint_id", "received_ts", "channel", "consumer_ref", "area_text", "text"]],
        "inspection_labels": i[["inspection_id", "meter_id", "inspected_on", "outcome", "inspector"]],
        "crews": cr[["crew_id", "zone", "skill", "status", "base"]],
        "holidays": h[["day", "name", "note"]],
    }


# ---------------------------------------------------------------- loading

def copy_frame(cur: psycopg.Cursor, table: str, df: pd.DataFrame) -> None:
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=False, date_format="%Y-%m-%dT%H:%M:%S%z")
    buf.seek(0)
    cols = ", ".join(df.columns)
    with cur.copy(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv)") as cp:
        while chunk := buf.read(1 << 20):
            cp.write(chunk)


def upsert_frame(cur: psycopg.Cursor, table: str, df: pd.DataFrame, key: str, update: bool) -> None:
    cur.execute(f"CREATE TEMP TABLE _stage (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP")
    copy_frame(cur, "_stage", df)
    cols = ", ".join(df.columns)
    action = ("DO UPDATE SET " + ", ".join(f"{c} = EXCLUDED.{c}" for c in df.columns if c != key)) if update else "DO NOTHING"
    cur.execute(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM _stage ON CONFLICT ({key}) {action}")
    cur.execute("DROP TABLE _stage")


def load_all(conn: psycopg.Connection, frames: dict[str, pd.DataFrame], quarantine: pd.DataFrame) -> None:
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("TRUNCATE meter_readings, clean_load, weather, outage_events, holidays, quarantine_rows")
        upsert_frame(cur, "feeders", frames["feeders"], "feeder_id", update=True)
        upsert_frame(cur, "meters", frames["meters"], "meter_id", update=True)
        for t in ["meter_readings", "clean_load", "weather", "outage_events", "holidays"]:
            copy_frame(cur, t, frames[t])
            log.info("loaded %s: %d rows", t, len(frames[t]))
        upsert_frame(cur, "crews", frames["crews"], "crew_id", update=True)
        upsert_frame(cur, "complaints", frames["complaints"], "complaint_id", update=False)
        upsert_frame(cur, "inspection_labels", frames["inspection_labels"], "inspection_id", update=False)
        copy_frame(cur, "quarantine_rows", quarantine)


# ---------------------------------------------------------------- report

def write_report(run_id: str, stats: dict, q: Quarantine, frames: dict[str, pd.DataFrame], seconds: float) -> str:
    lines = [
        "# Data quality report (generated by the pipeline)", "",
        f"Run `{run_id}` at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, {seconds:.0f} s.",
        "Regenerated on every run. Cleaning rules and thresholds: `services/platform/pipeline/rules.py`.",
        f"Read {len(SOURCES)} raw files from {store().kind} storage; checksums in "
        f"`gridsense-processed/runs/{run_id}/manifest.json`.", "",
        "## Rows loaded", "", "| Table | Rows | Estimated (interpolated or flagged E) |", "|---|---|---|",
    ]
    for t, df in frames.items():
        est = int(df["is_estimated"].sum()) if "is_estimated" in df else 0
        lines.append(f"| {t} | {len(df):,} | {est:,} |")
    lines += ["", "## Quarantined rows by file and reason", "", "| File: reason | Rows |", "|---|---|"]
    lines += [f"| {k} | {v:,} |" for k, v in sorted(q.counts().items())] or ["| none | 0 |"]
    lines += ["", "## Repairs and per-file statistics", "", "```json", json.dumps(stats, indent=2), "```", "",
              "## What downstream squads must know", "",
              "- All timestamps are UTC. The source systems run on IST hours, so `ts_start` values fall on :30 in UTC "
              "(00:00 IST = 18:30 UTC the previous day). Convert to Asia/Kolkata for hour-of-day features.",
              "- Readings logged off the hour (for example 16:45 IST) were moved to the start of their hour. "
              "Where an on-the-hour reading existed for the same hour, that one was kept.",
              "- Wh readings were divided by 1000, MW loads multiplied by 1000, Fahrenheit converted to Celsius.",
              "- Meter IDs were normalised (trimmed, upper case). `M000034 ` and `m000219` are real meters.",
              "- Gaps of up to 2 hours are interpolated and flagged `is_estimated = true`. Longer gaps are absent rows, never zeros.",
              "- Readings flagged `E` in the source are kept with `is_estimated = true`. Exclude them from features where they distort statistics.",
              "- Rows above 3 x sanctioned kW (meters) or 2.5 x rated kW (feeders) are in quarantine, not in the tables.",
              "- `holidays` is the raw calendar plus `pipeline/supplements/holidays_2024q4.csv` (October to December "
              "2024, decision record 0014). Both are illustrative: verify dates before relying on them.",
              "", "## Issues not resolved and what we may have missed", "",
              "- **Thresholds are loose.** 3 x sanctioned kW and 2.5 x rated kW catch impossible values only; kept values "
              "still reach about 3.0 x and 2.3 x, so smaller spikes pass through (decision record 0001).",
              "- **Interpolated weather hours are not flagged per row**: the `weather` table has no `is_estimated` "
              "column, so they are only counted here.",
              "- **Gaps over 2 hours stay missing.** Features that need a full day (lags, daily totals) see holes "
              "there; nothing fills them.",
              "- **The holiday calendar is illustrative**, the October to December 2024 part included. Regional "
              "holidays (for example a second Diwali day) and local events are not in it.",
              "- **Rules were set on January 2023 to September 2024.** The review data (October to December 2024) may "
              "bring new units, formats or loads above the thresholds; the quarantine counts above are the first "
              "place to look.",
              "- **Not checked:** whether meters on a feeder add up to the feeder's load, whether complaint areas "
              "match the feeder list exactly, and duplicates that differ in more than the key columns.",
              ""]
    text = "\n".join(lines)
    try:                                 # a local copy for the repo; the stored copy is saved with the run
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(text, encoding="utf-8")
    except OSError as e:                 # e.g. a read-only or foreign-owned mount: never fail the load for it
        log.warning("could not write %s: %s", REPORT, e)
    return text


def save_outputs(run_id: str, report: str, quarantine: pd.DataFrame) -> dict:
    """Manifest, quarantined rows and report side by side in storage, per run (nothing for a local folder)."""
    s = store()
    manifest = {"run_id": run_id, "source": s.kind, "files": SOURCES,
                "container": raw_store.RAW_CONTAINER if s.kind == "blob" else str(getattr(s, "root", ""))}
    out = {"manifest": s.save_run_output(run_id, "manifest.json", json.dumps(manifest, indent=2).encode())}
    if out["manifest"]:
        out["quarantine"] = s.save_run_output(run_id, "quarantine.csv", quarantine.to_csv(index=False).encode())
        out["report"] = s.save_run_output(run_id, "data_quality_report.md", report.encode())
    return out


# ---------------------------------------------------------------- entry point

def main() -> int:
    logging.basicConfig(level=logging.INFO, format='{"ts":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}')
    dsn = os.environ["PIPELINE_DATABASE_URL"]
    run_id = f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
    t0 = time.time()
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("INSERT INTO pipeline_runs (run_id, status) VALUES (%s, 'running')", (run_id,))
        try:
            q, stats = Quarantine(), {}
            feeders = clean_feeders(q)
            meters = clean_meters(q, feeders)
            frames = {"feeders": feeders, "meters": meters}
            frames["meter_readings"] = clean_meter_readings(q, meters, stats)
            frames["clean_load"] = clean_feeder_load(q, feeders, stats)
            frames["weather"] = clean_weather(q, stats)
            frames.update(clean_events(q, feeders, meters))
            qf = q.frame()
            conn.autocommit = False
            load_all(conn, frames, qf)
            conn.autocommit = True
            rows_in = sum(v.get("rows_in", 0) for v in stats.values() if isinstance(v, dict))
            report = write_report(run_id, stats, q, frames, time.time() - t0)
            try:
                outputs = save_outputs(run_id, report, qf)
            except Exception as e:                       # the load is committed; a storage hiccup must not undo it
                log.warning("could not save run outputs to storage: %s", e)
                outputs = {"error": repr(e)}
            detail = {"quarantine": q.counts(), "stats": stats, "source": store().kind, "sources": SOURCES,
                      "outputs": outputs}
            conn.execute(
                "UPDATE pipeline_runs SET status='success', finished=now(), rows_in=%s, rows_quarantined=%s, detail=%s WHERE run_id=%s",
                (rows_in, len(qf), json.dumps(detail), run_id))
            log.info("pipeline %s finished: %d rows in, %d quarantined", run_id, rows_in, len(qf))
            return 0
        except Exception as exc:  # record the failure, then fail loudly
            try:
                conn.rollback()
            except psycopg.Error:
                pass
            conn.autocommit = True
            conn.execute("UPDATE pipeline_runs SET status='failed', finished=now(), detail=%s WHERE run_id=%s",
                         (json.dumps({"error": repr(exc)}), run_id))
            log.exception("pipeline %s failed", run_id)
            return 1


if __name__ == "__main__":
    sys.exit(main())
