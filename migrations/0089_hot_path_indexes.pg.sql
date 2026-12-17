-- P1-08: hot-path queue/list indexes found by EXPLAIN QUERY PLAN review.
CREATE INDEX IF NOT EXISTS idx_turns_status_id ON turns(status, id);
CREATE INDEX IF NOT EXISTS idx_triggers_disposition_id ON triggers(disposition, id);
CREATE INDEX IF NOT EXISTS idx_tickets_tenant_state_id ON tickets(tenant_id, state, id DESC);
