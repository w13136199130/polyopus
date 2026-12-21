-- LV1-06A: plugin revocation list + stored public key for call-time signature checks.
CREATE TABLE IF NOT EXISTS plugin_revocations (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id   TEXT NOT NULL,
  plugin_id   TEXT NOT NULL,
  version     TEXT NOT NULL DEFAULT '',
  reason      TEXT NOT NULL DEFAULT '',
  revoked_by  TEXT NOT NULL DEFAULT '',
  revoked_at  INTEGER NOT NULL,
  UNIQUE (tenant_id, plugin_id, version)
);
CREATE INDEX IF NOT EXISTS idx_plugin_revocations_plugin
  ON plugin_revocations(tenant_id, plugin_id);
ALTER TABLE plugin_signatures ADD COLUMN public_key TEXT NOT NULL DEFAULT '';
