-- LV2-04: persistent steering queue + CAS-backed attachments.
CREATE TABLE IF NOT EXISTS attachments (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  attachment_id TEXT NOT NULL UNIQUE,
  thread_id     TEXT,
  owner_id      TEXT NOT NULL DEFAULT '',
  message_id    TEXT,
  filename      TEXT NOT NULL,
  mime          TEXT NOT NULL,
  size          INTEGER NOT NULL,
  sha256        TEXT NOT NULL,
  storage_key   TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'ready', -- uploading|ready|failed|deleted
  created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachments_thread
  ON attachments(tenant_id, thread_id);

CREATE TABLE IF NOT EXISTS steer_queue (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  steer_id      TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  turn_id       TEXT NOT NULL,
  kind          TEXT NOT NULL,              -- text|image|file
  payload_json  TEXT NOT NULL,
  status        TEXT NOT NULL,              -- queued|drained|removed|rejected
  created_at    INTEGER NOT NULL,
  drained_at    INTEGER
);
CREATE INDEX IF NOT EXISTS idx_steer_turn
  ON steer_queue(turn_id, status, created_at);
