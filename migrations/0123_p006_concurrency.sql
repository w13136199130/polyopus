-- P0-06: fenced leases and database-enforced active-work limits.
ALTER TABLE jobs ADD COLUMN lease_token TEXT;
ALTER TABLE tool_ledger ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT '';

-- A thread has at most one live turn. waiting_approval is intentionally not
-- part of this index because a system thread may run a human follow-up while
-- the ticket assignment is parked for approval (S8).
CREATE UNIQUE INDEX IF NOT EXISTS idx_turns_one_running
  ON turns(tenant_id, thread_id)
  WHERE status IN ('running', 'cancel_requested');

-- A report may have only one queued/running extraction at a time.
CREATE UNIQUE INDEX IF NOT EXISTS idx_report_runs_active
  ON report_extraction_runs(tenant_id, report_id)
  WHERE status IN ('queued', 'running');
