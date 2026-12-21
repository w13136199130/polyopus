-- D-05: durable memory extraction failure/DLQ jobs with idempotent retry.
-- Runtime table; derived from memory extraction fallback auditing.
CREATE TABLE IF NOT EXISTS memory_extraction_jobs (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id       TEXT NOT NULL,
  job_id          TEXT NOT NULL UNIQUE,
  owner_id        TEXT NOT NULL DEFAULT '',
  thread_id       TEXT NOT NULL DEFAULT '',
  fingerprint     TEXT NOT NULL,
  raw_event_ids_json TEXT NOT NULL DEFAULT '[]',
  raw_items_json  TEXT NOT NULL DEFAULT '[]',
  model           TEXT NOT NULL DEFAULT '',
  status          TEXT NOT NULL DEFAULT 'failed', -- failed|running|done
  attempts        INTEGER NOT NULL DEFAULT 0,
  error_code      TEXT,
  error_detail    TEXT,
  created_at      INTEGER NOT NULL,
  updated_at      INTEGER NOT NULL,
  UNIQUE (tenant_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_memory_extraction_jobs_status
  ON memory_extraction_jobs(tenant_id, status, id);
