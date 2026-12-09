-- CAP-08: published experts carry an immutable capability manifest.
-- The column is nullable so existing versions keep working; CAP-09 fills it
-- on publish and CAP-10 makes the engine read it for pinned threads.

ALTER TABLE agent_versions ADD COLUMN capabilities_json TEXT;
