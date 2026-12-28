-- Complete hot-migration support: durable file-change outbox, recycle trash,
-- final write barriers and unified DB+file migration run/step progress.
CREATE TABLE IF NOT EXISTS storage_file_outbox (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  category      TEXT NOT NULL,             -- attachments|exports|plugins|workspace
  key           TEXT NOT NULL,
  action        TEXT NOT NULL,             -- upsert|delete
  size          INTEGER NOT NULL DEFAULT 0,
  sha256        TEXT,
  actor_id      TEXT,
  source        TEXT NOT NULL DEFAULT '',
  created_at    INTEGER NOT NULL,
  processed_at  INTEGER,
  processed_by  TEXT
);
CREATE INDEX IF NOT EXISTS idx_storage_outbox_tenant
  ON storage_file_outbox(tenant_id, category, id);
CREATE INDEX IF NOT EXISTS idx_storage_outbox_pending
  ON storage_file_outbox(processed_at, id);

CREATE TABLE IF NOT EXISTS storage_trash (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  trash_id    TEXT NOT NULL UNIQUE,
  tenant_id   TEXT NOT NULL,
  category    TEXT NOT NULL,
  key         TEXT NOT NULL,
  trash_key   TEXT NOT NULL,
  store_kind  TEXT NOT NULL,               -- local|s3
  backend_id  TEXT NOT NULL DEFAULT '',
  size        INTEGER NOT NULL DEFAULT 0,
  sha256      TEXT,
  reason      TEXT NOT NULL DEFAULT '',
  created_at  INTEGER NOT NULL,
  restored_at INTEGER,
  purged_at   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_storage_trash_tenant
  ON storage_trash(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS migration_barriers (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id      TEXT NOT NULL UNIQUE,
  tenant_id   TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'open', -- open|released
  reason      TEXT NOT NULL DEFAULT '',
  opened_at   INTEGER NOT NULL,
  released_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_migration_barrier_active
  ON migration_barriers(tenant_id, status);

CREATE TABLE IF NOT EXISTS migration_runs (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id        TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  job_id        TEXT NOT NULL DEFAULT '',
  kind          TEXT NOT NULL DEFAULT 'sqlite_to_pg',
  status        TEXT NOT NULL DEFAULT 'queued', -- queued|running|done|failed|cancelled
  current_step  TEXT NOT NULL DEFAULT '',
  options_json  TEXT NOT NULL DEFAULT '{}',
  summary_json  TEXT NOT NULL DEFAULT '{}',
  error         TEXT NOT NULL DEFAULT '',
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  started_at    INTEGER,
  finished_at   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_migration_runs_tenant
  ON migration_runs(tenant_id, id);

CREATE TABLE IF NOT EXISTS migration_steps (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT NOT NULL,
  step_key     TEXT NOT NULL,
  seq          INTEGER NOT NULL,
  title        TEXT NOT NULL DEFAULT '',
  status       TEXT NOT NULL DEFAULT 'pending', -- pending|running|done|failed|skipped|cancelled
  progress     REAL NOT NULL DEFAULT 0,
  message      TEXT NOT NULL DEFAULT '',
  detail_json  TEXT NOT NULL DEFAULT '{}',
  started_at   INTEGER,
  finished_at  INTEGER,
  updated_at   INTEGER NOT NULL,
  UNIQUE (run_id, step_key)
);
CREATE INDEX IF NOT EXISTS idx_migration_steps_run
  ON migration_steps(run_id, seq);
