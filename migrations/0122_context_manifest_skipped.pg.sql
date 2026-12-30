-- P0-05: record context components deliberately skipped (e.g. memory disabled).
ALTER TABLE context_manifests ADD COLUMN skipped_json TEXT NOT NULL DEFAULT '[]';
