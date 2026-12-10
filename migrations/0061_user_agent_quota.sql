-- CAP-22a: per-user quota on one expert (scope='user_agent').
-- subject_id is the user; scope_id is the agent. Existing rows keep '' so
-- tenant/user/model limits stay unique exactly as before.
CREATE TABLE quota_limits_new (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  quota_id      TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  scope         TEXT NOT NULL,              -- tenant|user|model|user_agent
  scope_id      TEXT NOT NULL,              -- tenant|user|model|agent id
  subject_id    TEXT NOT NULL DEFAULT '',   -- user id; only for user_agent
  metric        TEXT NOT NULL,              -- tokens|cost|requests
  limit_value   INTEGER NOT NULL,
  window        TEXT NOT NULL,              -- day|month|absolute
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, scope, scope_id, subject_id, metric, window)
);

INSERT INTO quota_limits_new (
  id, quota_id, tenant_id, scope, scope_id, subject_id, metric,
  limit_value, window, updated_at
)
SELECT id, quota_id, tenant_id, scope, scope_id, '', metric,
       limit_value, window, updated_at
FROM quota_limits;

DROP TABLE quota_limits;

ALTER TABLE quota_limits_new RENAME TO quota_limits;
