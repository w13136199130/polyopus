-- v1.1 proactive care: per-user/per-expert settings + delivered event log.
CREATE TABLE IF NOT EXISTS proactive_settings (
  id                    INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id             TEXT NOT NULL,
  user_id               TEXT NOT NULL,
  agent_id              TEXT NOT NULL DEFAULT '',
  enabled               INTEGER NOT NULL DEFAULT 0,
  schedule_enabled      INTEGER NOT NULL DEFAULT 1,
  daily_time            TEXT NOT NULL DEFAULT '09:00',
  idle_hours            INTEGER NOT NULL DEFAULT 0,
  emotion_trigger       INTEGER NOT NULL DEFAULT 1,
  conversation_trigger  INTEGER NOT NULL DEFAULT 1,
  cooldown_hours        INTEGER NOT NULL DEFAULT 4,
  last_run_at           INTEGER,
  updated_at            INTEGER NOT NULL,
  UNIQUE (tenant_id, user_id, agent_id)
);

CREATE TABLE IF NOT EXISTS proactive_events (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id      TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  user_id       TEXT NOT NULL,
  agent_id      TEXT NOT NULL DEFAULT '',
  trigger_kind  TEXT NOT NULL,             -- schedule|idle|emotion|conversation|manual
  trigger_key   TEXT NOT NULL,
  status        TEXT NOT NULL,             -- sent|failed
  thread_id     TEXT,
  message_id    TEXT,
  message       TEXT NOT NULL,
  reason        TEXT,
  created_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, user_id, trigger_key)
);

CREATE INDEX IF NOT EXISTS idx_proactive_events_scope
  ON proactive_events(tenant_id, user_id, agent_id, created_at DESC);
