-- P1-09: durable per-group checkpoints for retrying failed report groups.
ALTER TABLE report_extraction_runs
  ADD COLUMN checkpoint_json TEXT NOT NULL DEFAULT '{}';
