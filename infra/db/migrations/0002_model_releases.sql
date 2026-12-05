-- Release history for the model gate and rollback (brief Figure 6). One row per decision.
CREATE TABLE IF NOT EXISTS model_releases (
  id BIGSERIAL PRIMARY KEY,
  model TEXT NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('register', 'promote', 'reject', 'rollback', 'needs_reevaluation')),
  from_version TEXT,
  to_version TEXT,
  decided_by TEXT NOT NULL,
  reason TEXT,
  detail JSONB,
  ts TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS ix_model_releases_model_ts ON model_releases (model, ts DESC);

-- Error scoring reads by day; staleness reads the newest actual per feeder.
CREATE INDEX IF NOT EXISTS ix_forecast_errors_day ON forecast_errors (day);
CREATE INDEX IF NOT EXISTS ix_clean_load_feeder_ts ON clean_load (feeder_id, ts_start DESC);

GRANT SELECT, INSERT ON model_releases TO app_rw;
GRANT USAGE, SELECT ON SEQUENCE model_releases_id_seq TO app_rw;
GRANT SELECT, INSERT, UPDATE, DELETE ON model_releases TO pipeline;
GRANT USAGE, SELECT ON SEQUENCE model_releases_id_seq TO pipeline;
