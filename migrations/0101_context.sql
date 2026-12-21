-- LV2-03: context compaction snapshots + provider-usage token calibration.
CREATE TABLE IF NOT EXISTS context_snapshots (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_id   TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  thread_id     TEXT NOT NULL,
  turn_id       TEXT NOT NULL,
  before_tokens INTEGER NOT NULL,
  after_tokens  INTEGER NOT NULL,
  strategy      TEXT NOT NULL,
  payload_ref   TEXT NOT NULL,
  created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ctx_snap
  ON context_snapshots(thread_id, created_at DESC);
CREATE TABLE IF NOT EXISTS context_calibrations (
  tenant_id  TEXT NOT NULL,
  model      TEXT NOT NULL,
  ratio      REAL NOT NULL DEFAULT 1.0,
  samples    INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (tenant_id, model)
);
