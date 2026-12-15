-- Generalize group-only grants into a shared resource ACL with user and group
-- principals. Existing group grants are copied before the old table is dropped.
CREATE TABLE resource_grants (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  grant_id       TEXT NOT NULL UNIQUE,
  tenant_id      TEXT NOT NULL,
  resource_type  TEXT NOT NULL,
  resource_key   TEXT NOT NULL,
  principal_type TEXT NOT NULL,              -- user|group
  principal_id   TEXT NOT NULL,
  permission     TEXT NOT NULL DEFAULT 'view',
  effect         TEXT NOT NULL DEFAULT 'allow',
  expires_at     INTEGER,
  granted_by     TEXT NOT NULL,
  created_at     INTEGER NOT NULL,
  updated_at     INTEGER NOT NULL,
  UNIQUE (tenant_id, resource_type, resource_key, principal_type,
          principal_id, permission)
);
CREATE INDEX idx_rg_resource
  ON resource_grants(tenant_id, resource_type, resource_key);
CREATE INDEX idx_rg_principal
  ON resource_grants(tenant_id, principal_type, principal_id);
CREATE INDEX idx_rg_expiry ON resource_grants(expires_at);

INSERT INTO resource_grants
  (grant_id, tenant_id, resource_type, resource_key, principal_type,
   principal_id, permission, effect, expires_at, granted_by, created_at,
   updated_at)
SELECT grant_id, tenant_id, resource_type, resource_key, 'group',
       group_id, permission, effect, expires_at, granted_by, created_at,
       updated_at
  FROM resource_group_grants;

DROP TABLE resource_group_grants;
