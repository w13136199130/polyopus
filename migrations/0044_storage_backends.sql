-- Storage backends: local roots and S3-compatible object storage.
CREATE TABLE storage_backends (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  backend_id    TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  name          TEXT NOT NULL,
  kind          TEXT NOT NULL,              -- local|s3
  config_json   TEXT NOT NULL,
  secret_enc    TEXT,
  status        TEXT NOT NULL DEFAULT 'active', -- active|error|disabled
  is_default    INTEGER NOT NULL DEFAULT 0,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, name)
);

CREATE UNIQUE INDEX uq_storage_backends_default
  ON storage_backends(tenant_id) WHERE is_default = 1;

ALTER TABLE agents ADD COLUMN storage_backend_id TEXT;

CREATE INDEX idx_agents_storage_backend
  ON agents(tenant_id, storage_backend_id);
