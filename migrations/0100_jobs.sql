-- LV2-01: unified durable job runtime (queue, lease, retries, dead-letter,
-- idempotency key, cancellation and replay). Derived runtime table.
CREATE TABLE IF NOT EXISTS jobs (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id          TEXT NOT NULL UNIQUE,
  tenant_id       TEXT NOT NULL DEFAULT '',
  queue           TEXT NOT NULL,
  kind            TEXT NOT NULL DEFAULT '',
  payload_json    TEXT NOT NULL DEFAULT '{}',
  status          TEXT NOT NULL DEFAULT 'pending', -- pending|running|done|dead|cancelled
  priority        INTEGER NOT NULL DEFAULT 0,
  attempts        INTEGER NOT NULL DEFAULT 0,
  max_attempts    INTEGER NOT NULL DEFAULT 5,
  idempotency_key TEXT NOT NULL DEFAULT '',
  lease_owner     TEXT,
  lease_until     INTEGER,
  heartbeat_at    INTEGER,
  run_after       INTEGER NOT NULL DEFAULT 0,
  error_code      TEXT NOT NULL DEFAULT '',
  error_text      TEXT NOT NULL DEFAULT '',
  result_json     TEXT,
  created_at      INTEGER NOT NULL,
  updated_at      INTEGER NOT NULL,
  finished_at     INTEGER
);
CREATE INDEX IF NOT EXISTS idx_jobs_due
  ON jobs(status, run_after, priority DESC, id);
CREATE INDEX IF NOT EXISTS idx_jobs_queue
  ON jobs(queue, status, id);
CREATE INDEX IF NOT EXISTS idx_jobs_tenant
  ON jobs(tenant_id, status, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_idempotency
  ON jobs(queue, idempotency_key)
  WHERE idempotency_key != '';
