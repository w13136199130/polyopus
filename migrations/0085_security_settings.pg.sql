-- Security protection settings (tool approval, sensitive paths, API Key
-- redaction, command guard, skill scan mode). One row per tenant.
CREATE TABLE IF NOT EXISTS security_settings (
  tenant_id    TEXT PRIMARY KEY,
  config_json  TEXT NOT NULL DEFAULT '{}',
  updated_at   INTEGER NOT NULL DEFAULT 0,
  updated_by   TEXT
);
