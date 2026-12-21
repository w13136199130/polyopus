-- D-06: skill usage records tied to thread/turn/run for explainable recall
-- and "which skills did this turn use" message chips.
CREATE TABLE IF NOT EXISTS skill_usage (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  skill_id      TEXT NOT NULL,
  skill_name    TEXT NOT NULL DEFAULT '',
  content_hash  TEXT NOT NULL DEFAULT '',
  thread_id     TEXT NOT NULL DEFAULT '',
  turn_id       TEXT NOT NULL DEFAULT '',
  run_id        TEXT NOT NULL DEFAULT '',
  agent_id      TEXT NOT NULL DEFAULT '',
  reason        TEXT NOT NULL DEFAULT 'skill.read',
  created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_usage_skill
  ON skill_usage(tenant_id, skill_id, created_at);
CREATE INDEX IF NOT EXISTS idx_skill_usage_turn
  ON skill_usage(tenant_id, thread_id, turn_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_skill_usage_unique
  ON skill_usage(tenant_id, thread_id, turn_id, skill_id);
