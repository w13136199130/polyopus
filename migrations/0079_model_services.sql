-- Additional model families: embedding / generation / voice / decision / search
-- services and family-level settings. Presets live in code and are materialized
-- lazily when configured; custom providers get their own rows.
CREATE TABLE model_services (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  service_id    TEXT NOT NULL UNIQUE,
  family        TEXT NOT NULL,              -- embedding|generation|voice_stt|voice_tts|decision|search
  provider_key  TEXT NOT NULL,
  name          TEXT NOT NULL,
  kind          TEXT NOT NULL,
  base_url      TEXT,
  api_key_enc   TEXT,
  status        TEXT NOT NULL DEFAULT 'unconfigured',
  enabled       INTEGER NOT NULL DEFAULT 0,
  config_json   TEXT NOT NULL DEFAULT '{}',
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, family, provider_key)
);
CREATE INDEX idx_model_services_family
  ON model_services(tenant_id, family);

CREATE TABLE model_family_settings (
  tenant_id           TEXT NOT NULL,
  family              TEXT NOT NULL,
  enabled             INTEGER NOT NULL DEFAULT 0,
  default_service_id  TEXT,
  config_json         TEXT NOT NULL DEFAULT '{}',
  updated_at          INTEGER NOT NULL,
  PRIMARY KEY (tenant_id, family)
);
