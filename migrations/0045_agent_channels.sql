-- Per-expert channel binding: one channel routes to at most one expert.
CREATE TABLE IF NOT EXISTS agent_channels (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  agent_id      TEXT NOT NULL,
  channel_id    TEXT NOT NULL,
  enabled       INTEGER NOT NULL DEFAULT 1,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, channel_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_channels_agent
  ON agent_channels(tenant_id, agent_id);
