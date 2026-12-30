-- P1-03: durable inline subagent runs driven by a worker with leases.
ALTER TABLE subagent_runs ADD COLUMN lease_owner TEXT;
ALTER TABLE subagent_runs ADD COLUMN lease_until INTEGER;
ALTER TABLE subagent_runs ADD COLUMN heartbeat_at INTEGER;
ALTER TABLE subagent_runs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE subagent_runs ADD COLUMN result_json TEXT;
ALTER TABLE subagent_runs ADD COLUMN error_json TEXT;
ALTER TABLE subagent_runs ADD COLUMN durable INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_subagent_runs_claim
  ON subagent_runs(tenant_id, status, created_at);
