-- User groups are the tenant-level container for future resource grants.
-- Members are plain user ids; a group never grants permissions by itself.
CREATE TABLE groups (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id      TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  name          TEXT NOT NULL,
  description   TEXT,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, name)
);
CREATE INDEX idx_groups_tenant ON groups(tenant_id, updated_at DESC);

CREATE TABLE group_members (
  group_id      TEXT NOT NULL,
  user_id       TEXT NOT NULL,
  created_at    INTEGER NOT NULL,
  PRIMARY KEY (group_id, user_id)
);
CREATE INDEX idx_group_members_user ON group_members(user_id);
