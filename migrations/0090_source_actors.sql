-- P2-11: external identity mapping table used by channel/webhook quota
-- resolution (domains/usage/quota.py::subject_for_actor). Previously only
-- present in docs/31 DDL with a runtime table-existence guard.
CREATE TABLE IF NOT EXISTS source_actors (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_id       TEXT NOT NULL UNIQUE,
  tenant_id      TEXT NOT NULL,
  source_kind    TEXT NOT NULL,
  external_id    TEXT NOT NULL,
  display_name   TEXT,
  kind           TEXT NOT NULL DEFAULT 'human',
  linked_user_id TEXT,
  status         TEXT NOT NULL DEFAULT 'active',
  metadata_json  TEXT,
  created_at     INTEGER NOT NULL,
  updated_at     INTEGER NOT NULL,
  UNIQUE (tenant_id, source_kind, external_id)
);

CREATE INDEX IF NOT EXISTS idx_actor_link
  ON source_actors(tenant_id, linked_user_id);

CREATE INDEX IF NOT EXISTS idx_actor_status
  ON source_actors(tenant_id, status);
