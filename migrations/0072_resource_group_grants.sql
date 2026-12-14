-- Read grants from user groups to tenant resources. Writes stay owner-only;
-- `permission` is kept for the future edit/manage levels and is `view` today.
CREATE TABLE resource_group_grants (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  grant_id      TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  resource_type TEXT NOT NULL,
  resource_key  TEXT NOT NULL,
  group_id      TEXT NOT NULL,
  permission    TEXT NOT NULL DEFAULT 'view',
  effect        TEXT NOT NULL DEFAULT 'allow',
  expires_at    INTEGER,
  granted_by    TEXT NOT NULL,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, resource_type, resource_key, group_id, permission)
);
CREATE INDEX idx_rgg_resource
  ON resource_group_grants(tenant_id, resource_type, resource_key);
CREATE INDEX idx_rgg_group
  ON resource_group_grants(tenant_id, group_id);
CREATE INDEX idx_rgg_expiry ON resource_group_grants(expires_at);
