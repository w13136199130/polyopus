-- D-04: durable embedding/reindex job queue with concurrency 1, retries and
-- dead-letter state. Derived runtime table (not docs/31 first-version DDL).
CREATE TABLE IF NOT EXISTS knowledge_embedding_jobs (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  job_id        TEXT NOT NULL UNIQUE,
  kb_id         TEXT NOT NULL,
  doc_id        TEXT NOT NULL DEFAULT '',
  kind          TEXT NOT NULL DEFAULT 'embed', -- embed|rebuild
  status        TEXT NOT NULL DEFAULT 'pending', -- pending|running|done|dead
  attempts      INTEGER NOT NULL DEFAULT 0,
  max_attempts  INTEGER NOT NULL DEFAULT 3,
  error_code    TEXT,
  error_detail  TEXT,
  locked_at     INTEGER,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, kb_id, doc_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_jobs_queue
  ON knowledge_embedding_jobs(tenant_id, status, id);
