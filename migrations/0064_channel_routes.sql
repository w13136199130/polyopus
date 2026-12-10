-- Channel multi-expert routing: one channel may route to different experts
-- by command/mention/keyword/sender; the resolved expert sticks per external
-- thread until an explicit command/mention switches it.
CREATE TABLE channel_routes (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  route_id      TEXT NOT NULL UNIQUE,
  channel_id    TEXT NOT NULL,
  priority      INTEGER NOT NULL DEFAULT 100,
  match_type    TEXT NOT NULL,              -- command|mention|keyword|sender|default
  pattern       TEXT NOT NULL DEFAULT '',
  agent_id      TEXT NOT NULL,
  enabled       INTEGER NOT NULL DEFAULT 1,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, channel_id, priority)
);

CREATE INDEX idx_channel_routes_channel
  ON channel_routes(tenant_id, channel_id, enabled, priority);

CREATE TABLE channel_route_state (
  tenant_id     TEXT NOT NULL,
  channel_id    TEXT NOT NULL,
  thread_key    TEXT NOT NULL,
  agent_id      TEXT NOT NULL,
  route_id      TEXT NOT NULL DEFAULT '',
  updated_at    INTEGER NOT NULL,
  PRIMARY KEY (tenant_id, channel_id, thread_key)
);
