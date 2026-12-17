-- Application settings: encrypted environment variables and per-tenant
-- observability / captcha / passkey configuration.
CREATE TABLE IF NOT EXISTS app_env_vars (
  tenant_id  TEXT NOT NULL,
  name       TEXT NOT NULL,
  value_enc  TEXT NOT NULL,
  is_secret  INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (tenant_id, name)
);

CREATE TABLE IF NOT EXISTS app_settings (
  tenant_id    TEXT PRIMARY KEY,
  config_json  TEXT NOT NULL DEFAULT '{}',
  updated_at   INTEGER NOT NULL DEFAULT 0,
  updated_by   TEXT
);
