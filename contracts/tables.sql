-- GridSense shared data contract (starter). Owned by the Platform squad.
-- Change only through a pull request that every consuming squad approves.
-- All timestamps are TIMESTAMPTZ stored in UTC. ts_start is the instant an hour BEGINS.

CREATE TABLE feeders (
  feeder_id TEXT PRIMARY KEY, zone TEXT NOT NULL, rated_kw DOUBLE PRECISION,
  area_type TEXT, areas TEXT);

CREATE TABLE meters (
  meter_id TEXT PRIMARY KEY, feeder_id TEXT NOT NULL REFERENCES feeders(feeder_id),
  category TEXT NOT NULL, sanctioned_kw DOUBLE PRECISION, install_date DATE, locality TEXT);

CREATE TABLE meter_readings (
  meter_id TEXT NOT NULL REFERENCES meters(meter_id), ts_start TIMESTAMPTZ NOT NULL,
  kwh DOUBLE PRECISION, is_estimated BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (meter_id, ts_start));

CREATE TABLE clean_load (
  feeder_id TEXT NOT NULL REFERENCES feeders(feeder_id), ts_start TIMESTAMPTZ NOT NULL,
  load_kw DOUBLE PRECISION, is_estimated BOOLEAN NOT NULL DEFAULT FALSE,
  PRIMARY KEY (feeder_id, ts_start));

CREATE TABLE weather (
  zone TEXT NOT NULL, ts_start TIMESTAMPTZ NOT NULL,
  temp_c DOUBLE PRECISION, humidity_pct DOUBLE PRECISION, PRIMARY KEY (zone, ts_start));

CREATE TABLE quarantine_rows (
  id BIGSERIAL PRIMARY KEY, source_file TEXT, row_number BIGINT, reason TEXT NOT NULL,
  raw_row TEXT, ingested_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE forecasts (
  feeder_id TEXT NOT NULL, target_ts TIMESTAMPTZ NOT NULL, predicted_kw DOUBLE PRECISION NOT NULL,
  model_version TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (feeder_id, target_ts, model_version));

CREATE TABLE forecast_errors (
  feeder_id TEXT NOT NULL, day DATE NOT NULL, wape DOUBLE PRECISION, rmse DOUBLE PRECISION,
  model_version TEXT NOT NULL, PRIMARY KEY (feeder_id, day, model_version));

CREATE TABLE anomaly_scores (
  run_id TEXT NOT NULL, meter_id TEXT NOT NULL, score DOUBLE PRECISION NOT NULL, rank INTEGER NOT NULL,
  reasons JSONB, model_version TEXT NOT NULL, scored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, meter_id));

CREATE TABLE inspection_labels (
  inspection_id TEXT PRIMARY KEY, meter_id TEXT NOT NULL, inspected_on DATE,
  outcome TEXT NOT NULL CHECK (outcome IN ('confirmed','false_positive','no_issue','access_denied')),
  inspector TEXT);

CREATE TABLE complaints (
  complaint_id TEXT PRIMARY KEY, received_ts TIMESTAMPTZ NOT NULL, channel TEXT,
  consumer_ref TEXT, area_text TEXT, text TEXT NOT NULL);

CREATE TABLE outage_events (
  event_id TEXT PRIMARY KEY, feeder_id TEXT NOT NULL, start_ts TIMESTAMPTZ NOT NULL,
  end_ts TIMESTAMPTZ, cause TEXT, planned BOOLEAN NOT NULL DEFAULT FALSE);

CREATE TABLE crews (
  crew_id TEXT PRIMARY KEY, zone TEXT NOT NULL, skill TEXT, status TEXT, base TEXT);

CREATE TABLE agent_runs (
  run_id TEXT PRIMARY KEY, complaint_id TEXT, status TEXT NOT NULL, priority_score DOUBLE PRECISION,
  priority_breakdown JSONB, plan JSONB, model_version TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE agent_steps (
  run_id TEXT NOT NULL REFERENCES agent_runs(run_id), step_no INTEGER NOT NULL, tool TEXT NOT NULL,
  args JSONB, result JSONB, ts TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (run_id, step_no));

CREATE TABLE tickets (
  ticket_id TEXT PRIMARY KEY, run_id TEXT, priority DOUBLE PRECISION, status TEXT NOT NULL,
  approved_by TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE audit_log (
  id BIGSERIAL PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL, object TEXT,
  ts TIMESTAMPTZ NOT NULL DEFAULT now(), request_id TEXT, detail JSONB);
