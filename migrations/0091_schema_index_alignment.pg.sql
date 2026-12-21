-- D-01: align channel_messages indexes documented in docs/31 with migrations.
CREATE INDEX IF NOT EXISTS idx_chmsg_thread
  ON channel_messages(tenant_id, thread_id, created_at);
CREATE INDEX IF NOT EXISTS idx_chmsg_actor
  ON channel_messages(tenant_id, actor_id, created_at);
