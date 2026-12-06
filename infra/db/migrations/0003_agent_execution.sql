-- Operations agent: execution after approval (decision record 0008).
-- A ticket is drafted when the plan is made (status 'draft') and opened on approval; a dispatch happens only after
-- approval, at most once per run: the idempotency key and run_id are both unique, and the crew's status changes
-- only when the dispatch row was inserted.
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS feeder_id TEXT;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS crew_id TEXT;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS action TEXT;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS summary TEXT;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS dispatches (
  idempotency_key TEXT PRIMARY KEY,
  run_id TEXT NOT NULL UNIQUE,
  ticket_id TEXT NOT NULL,
  crew_id TEXT NOT NULL,
  feeder_id TEXT,
  requested_by TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('dispatched', 'crew_unavailable')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now());

GRANT SELECT, INSERT, UPDATE ON dispatches TO app_rw;
GRANT UPDATE (status) ON crews TO app_rw;          -- the agent may change a crew's status, nothing else about it
GRANT SELECT ON dispatches TO pipeline;
