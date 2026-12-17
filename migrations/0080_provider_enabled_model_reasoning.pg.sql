-- Provider enable switch and model reasoning/capability defaults are stored
-- in the existing models.caps_json; providers keep disabled configurations.
ALTER TABLE providers ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;
CREATE INDEX IF NOT EXISTS idx_providers_enabled ON providers(tenant_id, enabled);
