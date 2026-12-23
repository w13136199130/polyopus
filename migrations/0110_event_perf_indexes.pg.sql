-- O-16: hot-path indexes for claim/observe queries and retention pruning.
CREATE INDEX IF NOT EXISTS idx_turns_thread_status ON turns(thread_id, status);
CREATE INDEX IF NOT EXISTS idx_turns_tenant_updated ON turns(tenant_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_deleg_child_thread
  ON delegations(tenant_id, child_thread_id, id);
CREATE INDEX IF NOT EXISTS idx_deleg_run_state
  ON delegations(tenant_id, parent_run_id, state);
CREATE INDEX IF NOT EXISTS idx_toolcall_status_heartbeat
  ON tool_calls(status, heartbeat_at);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
