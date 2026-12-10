-- CAP-24: remember where a catalog-installed subagent came from so a stale
-- copy can be shown as upgradable. content_hash is the fallback when the
-- upstream catalog has no version number.
ALTER TABLE subagents ADD COLUMN catalog_version TEXT;
ALTER TABLE subagents ADD COLUMN content_hash TEXT;

CREATE INDEX IF NOT EXISTS idx_subagents_catalog
  ON subagents(tenant_id, catalog_id, updated_at);
