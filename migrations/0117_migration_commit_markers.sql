-- Two-phase cutover marker: records that a migration run committed to the
-- target database so crash recovery never silently falls back to the source.
CREATE TABLE IF NOT EXISTS migration_commit_markers (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id          TEXT NOT NULL UNIQUE,
  tenant_id       TEXT NOT NULL,
  switch_id       TEXT NOT NULL UNIQUE,
  epoch           INTEGER NOT NULL DEFAULT 1,
  schema_version  INTEGER NOT NULL DEFAULT 0,
  source_snapshot TEXT NOT NULL DEFAULT '',
  target          TEXT NOT NULL DEFAULT '',
  state           TEXT NOT NULL DEFAULT 'committed',
  committed_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_migration_commit_tenant
  ON migration_commit_markers(tenant_id, id);
