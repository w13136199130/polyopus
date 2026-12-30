-- P1-09: human review field edits and immutable before/after revisions.
CREATE TABLE IF NOT EXISTS report_review_edits (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id   TEXT NOT NULL,
  edit_id     TEXT NOT NULL UNIQUE,
  run_id      TEXT NOT NULL,
  report_id   TEXT NOT NULL,
  field_key   TEXT NOT NULL,
  field_name  TEXT NOT NULL DEFAULT '',
  action      TEXT NOT NULL,
  value       TEXT,
  note        TEXT NOT NULL DEFAULT '',
  actor_id    TEXT NOT NULL,
  before_json TEXT NOT NULL DEFAULT '{}',
  after_json  TEXT NOT NULL DEFAULT '{}',
  created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_report_review_run
  ON report_review_edits(tenant_id, run_id, id DESC);
ALTER TABLE report_extraction_runs ADD COLUMN review_json TEXT NOT NULL DEFAULT '{}';
