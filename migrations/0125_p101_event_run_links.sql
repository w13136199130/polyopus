-- P1-01: event projection links for unified AgentRun/PlanTask queries.
ALTER TABLE events ADD COLUMN task_id TEXT;
ALTER TABLE events ADD COLUMN plan_id TEXT;
CREATE INDEX IF NOT EXISTS idx_events_run
  ON events(tenant_id, run_id, seq);
CREATE INDEX IF NOT EXISTS idx_events_task
  ON events(tenant_id, task_id, seq);
