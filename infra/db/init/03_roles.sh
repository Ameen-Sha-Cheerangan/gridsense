#!/bin/bash
# Least-privilege roles. The pipeline writes the raw-derived tables; services get read access
# plus write access only to the tables they own.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE pipeline LOGIN PASSWORD '${PIPELINE_DB_PASSWORD}';
CREATE ROLE app_rw LOGIN PASSWORD '${APP_DB_PASSWORD}';
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public TO pipeline;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO pipeline;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO app_rw;
GRANT INSERT, UPDATE ON anomaly_scores, inspection_labels, forecasts, forecast_errors,
  agent_runs, agent_steps, tickets, audit_log TO app_rw;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_rw;
SQL
