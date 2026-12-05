-- Additive changes owned by the Platform squad. Nothing in 01_tables.sql (the contract) is altered.

-- Holiday calendar for the Forecast squad (holidays.csv has no table in the starter contract).
CREATE TABLE IF NOT EXISTS holidays (
  day DATE PRIMARY KEY, name TEXT NOT NULL, note TEXT);

-- One row per pipeline run, read by GET /api/v1/platform/pipeline-status.
CREATE TABLE IF NOT EXISTS pipeline_runs (
  run_id TEXT PRIMARY KEY, status TEXT NOT NULL, started TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished TIMESTAMPTZ, rows_in BIGINT, rows_quarantined BIGINT, detail JSONB);

-- Indexes for the time-range queries every squad runs.
CREATE INDEX IF NOT EXISTS ix_meter_readings_ts ON meter_readings (ts_start);
CREATE INDEX IF NOT EXISTS ix_clean_load_ts ON clean_load (ts_start);
CREATE INDEX IF NOT EXISTS ix_meters_feeder ON meters (feeder_id);
CREATE INDEX IF NOT EXISTS ix_complaints_ts ON complaints (received_ts);
CREATE INDEX IF NOT EXISTS ix_outage_feeder_ts ON outage_events (feeder_id, start_ts);
CREATE INDEX IF NOT EXISTS ix_anomaly_scores_run_rank ON anomaly_scores (run_id, rank);
CREATE INDEX IF NOT EXISTS ix_forecasts_feeder_ts ON forecasts (feeder_id, target_ts);
CREATE INDEX IF NOT EXISTS ix_quarantine_source ON quarantine_rows (source_file);
