-- GridSense shared data contract (starter). Owned by the Platform squad.
-- Change only through a pull request that every consuming squad approves.
-- All timestamps are TIMESTAMPTZ stored in UTC. ts_start is the instant an hour BEGINS.
-- The database is created from infra/db/init and changed only by infra/db/migrations; this file describes the
-- result (documentation only, nothing runs it). Columns and tables added later name the file that added them.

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
  approved_by TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  -- 0003_agent_execution.sql: drafted with the plan (status 'draft'), opened on approval (decision record 0008)
  feeder_id TEXT, crew_id TEXT, action TEXT, summary TEXT, decided_at TIMESTAMPTZ);

CREATE TABLE audit_log (
  id BIGSERIAL PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL, object TEXT,
  ts TIMESTAMPTZ NOT NULL DEFAULT now(), request_id TEXT, detail JSONB);

-- ---- infra/db/init/02_platform_additions.sql ----

CREATE TABLE holidays (
  day DATE PRIMARY KEY, name TEXT NOT NULL, note TEXT);

CREATE TABLE pipeline_runs (
  run_id TEXT PRIMARY KEY, status TEXT NOT NULL, started TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished TIMESTAMPTZ, rows_in BIGINT, rows_quarantined BIGINT, detail JSONB);

-- ---- 0002_model_releases.sql: release history for the model gate and rollback (decision record 0003) ----

CREATE TABLE model_releases (
  id BIGSERIAL PRIMARY KEY, model TEXT NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('register', 'promote', 'reject', 'rollback', 'needs_reevaluation')),
  from_version TEXT, to_version TEXT, decided_by TEXT NOT NULL, reason TEXT, detail JSONB,
  ts TIMESTAMPTZ NOT NULL DEFAULT now());

-- ---- 0003_agent_execution.sql: at most one dispatch per run, only after approval (decision record 0008) ----

CREATE TABLE dispatches (
  idempotency_key TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE, ticket_id TEXT NOT NULL,
  crew_id TEXT NOT NULL, feeder_id TEXT, requested_by TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('dispatched', 'crew_unavailable')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now());

-- ---- 0004_knowledge_documents.sql: documents registered or uploaded to the knowledge index (record 0010) ----
-- A row without a file is a registration (status 'pending_ingest', shown as DOC-<id>).

CREATE TABLE knowledge_documents (
  id BIGSERIAL PRIMARY KEY, doc_id TEXT, title TEXT NOT NULL, version TEXT NOT NULL, effective TEXT,
  status TEXT NOT NULL CHECK (status IN ('pending_ingest', 'current', 'superseded')),
  filename TEXT, sha256 TEXT, pdf BYTEA, pages INT, passages INT, registered_by TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), indexed_at TIMESTAMPTZ,
  UNIQUE (title, version), CHECK ((pdf IS NULL) = (status = 'pending_ingest')));
CREATE UNIQUE INDEX ux_knowledge_documents_doc_version ON knowledge_documents (doc_id, version)
  WHERE doc_id IS NOT NULL;

-- ---- 0005_answer_feedback.sql: thumbs up or down on knowledge answers (decision record 0023) ----

CREATE TABLE answer_feedback (
  id BIGSERIAL PRIMARY KEY, rating TEXT NOT NULL CHECK (rating IN ('up', 'down')), note TEXT,
  question TEXT NOT NULL, answer TEXT, refused BOOLEAN NOT NULL, citations JSONB NOT NULL,
  index_version TEXT NOT NULL, generation_mode TEXT NOT NULL, model TEXT, prompt_version TEXT,
  username TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
