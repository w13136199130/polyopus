-- Flood-impact report library and asynchronous structured extraction runs.
CREATE TABLE IF NOT EXISTS report_documents (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id   TEXT NOT NULL,
  report_id   TEXT NOT NULL UNIQUE,
  filename    TEXT NOT NULL,
  mime        TEXT NOT NULL DEFAULT '',
  size        INTEGER NOT NULL DEFAULT 0,
  sha256      TEXT NOT NULL DEFAULT '',
  storage_key TEXT NOT NULL DEFAULT '',
  page_count  INTEGER NOT NULL DEFAULT 0,
  parse_status TEXT NOT NULL DEFAULT 'stored',
  parse_error TEXT NOT NULL DEFAULT '',
  parsed_key  TEXT NOT NULL DEFAULT '',
  attachment_id TEXT NOT NULL DEFAULT '',
  thread_id   TEXT NOT NULL DEFAULT '',
  kb_id       TEXT NOT NULL DEFAULT '',
  created_by  TEXT NOT NULL DEFAULT '',
  created_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_report_documents_tenant
  ON report_documents(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS report_extraction_runs (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id    TEXT NOT NULL,
  run_id       TEXT NOT NULL UNIQUE,
  report_id    TEXT NOT NULL,
  job_id       TEXT NOT NULL DEFAULT '',
  template_id  TEXT NOT NULL DEFAULT 'flood_impact_v1',
  model_hint   TEXT NOT NULL DEFAULT '',
  status       TEXT NOT NULL DEFAULT 'queued',
  stage        TEXT NOT NULL DEFAULT 'queued',
  progress     REAL NOT NULL DEFAULT 0,
  result_json  TEXT NOT NULL DEFAULT '',
  markdown_key TEXT NOT NULL DEFAULT '',
  docx_key     TEXT NOT NULL DEFAULT '',
  json_key     TEXT NOT NULL DEFAULT '',
  error_code   TEXT NOT NULL DEFAULT '',
  error_text   TEXT NOT NULL DEFAULT '',
  created_by   TEXT NOT NULL DEFAULT '',
  created_at   INTEGER NOT NULL,
  updated_at   INTEGER NOT NULL,
  finished_at  INTEGER
);
CREATE INDEX IF NOT EXISTS idx_report_runs_tenant
  ON report_extraction_runs(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_report_runs_report
  ON report_extraction_runs(tenant_id, report_id, created_at);
