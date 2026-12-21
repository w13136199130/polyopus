-- LV1-03: managed secrets with dual-version rotation history
-- (previous_ciphertext/previous_version allow rollback to the prior value).
CREATE TABLE IF NOT EXISTS secrets (
  id                  INTEGER PRIMARY KEY AUTOINCREMENT,
  secret_id           TEXT NOT NULL UNIQUE,
  tenant_id           TEXT NOT NULL,
  name                TEXT NOT NULL,
  ciphertext          TEXT NOT NULL,
  version             INTEGER NOT NULL DEFAULT 1,
  previous_ciphertext TEXT,
  previous_version    INTEGER,
  created_at          INTEGER NOT NULL,
  rotated_at          INTEGER,
  UNIQUE (tenant_id, name)
);
