-- P0-07: frozen report run parameters/outcomes and persisted coverage.
ALTER TABLE report_extraction_runs ADD COLUMN provider TEXT NOT NULL DEFAULT '';
ALTER TABLE report_extraction_runs ADD COLUMN model TEXT NOT NULL DEFAULT '';
ALTER TABLE report_extraction_runs ADD COLUMN requested_model TEXT NOT NULL DEFAULT '';
ALTER TABLE report_extraction_runs ADD COLUMN params_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE report_extraction_runs ADD COLUMN group_status_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE report_extraction_runs ADD COLUMN coverage_json TEXT NOT NULL DEFAULT '{}';
