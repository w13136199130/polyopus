-- v1.1 manual emotion diary entries (per user, optionally scoped to one expert).
CREATE TABLE IF NOT EXISTS emotion_diaries (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  user_id       TEXT NOT NULL,
  agent_id      TEXT,
  mood          TEXT NOT NULL,
  note          TEXT NOT NULL,
  created_at    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_emotion_diaries_scope
  ON emotion_diaries(tenant_id, user_id, agent_id, created_at);
