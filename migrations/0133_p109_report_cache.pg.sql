-- P1-09: versioned report-extraction cache key for force/retry reuse.
ALTER TABLE report_extraction_runs ADD COLUMN cache_key TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_report_runs_cache
  ON report_extraction_runs(tenant_id, cache_key, status);
