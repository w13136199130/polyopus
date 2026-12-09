-- v1.1 memory extraction settings (per user, optionally per expert).
CREATE TABLE IF NOT EXISTS memory_settings (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id         TEXT NOT NULL,
  user_id           TEXT NOT NULL,
  agent_id          TEXT NOT NULL DEFAULT '',
  enabled           INTEGER NOT NULL DEFAULT 1,
  capture_mode      TEXT NOT NULL DEFAULT 'turn_end', -- turn_end|idle|interval
  idle_minutes      INTEGER NOT NULL DEFAULT 15,
  interval_minutes  INTEGER NOT NULL DEFAULT 60,
  last_run_at       INTEGER,
  updated_at        INTEGER NOT NULL,
  UNIQUE (tenant_id, user_id, agent_id)
);
