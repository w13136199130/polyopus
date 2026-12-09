-- CAP-16: attribute child model usage to the subagent/delegation and freeze
-- the capability hash on the child run.

ALTER TABLE usage_ledger ADD COLUMN subagent_id TEXT;
ALTER TABLE usage_ledger ADD COLUMN delegation_id TEXT;
ALTER TABLE subagent_runs ADD COLUMN capabilities_hash TEXT;

CREATE INDEX IF NOT EXISTS idx_usage_subagent
  ON usage_ledger(tenant_id, created_at, subagent_id);
