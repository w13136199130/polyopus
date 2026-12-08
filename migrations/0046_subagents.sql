-- v1.1 subagents: independent definitions owned by one expert.
-- Supersedes agent_subagents (which pointed at published experts); existing
-- bindings are copied into definitions before the legacy table is dropped.

CREATE TABLE IF NOT EXISTS subagents (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  agent_id      TEXT NOT NULL,
  subagent_id   TEXT NOT NULL,               -- slug, unique per expert
  name          TEXT NOT NULL,
  description   TEXT NOT NULL DEFAULT '',
  emoji         TEXT NOT NULL DEFAULT '',
  color         TEXT NOT NULL DEFAULT '',
  instructions  TEXT NOT NULL DEFAULT '',
  model         TEXT,
  source        TEXT NOT NULL DEFAULT 'created', -- created|catalog|migrated
  catalog_id    TEXT,
  enabled       INTEGER NOT NULL DEFAULT 1,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, agent_id, subagent_id)
);

INSERT OR IGNORE INTO subagents (
  tenant_id, agent_id, subagent_id, name, description, emoji, color,
  instructions, model, source, catalog_id, enabled, created_at, updated_at
)
SELECT s.tenant_id, s.agent_id, a.agent_id, a.name,
       COALESCE(a.description, ''), '', '',
       COALESCE(json_extract(v.config_json, '$.systemPrompt'), ''),
       a.model, 'migrated', NULL, s.enabled,
       CAST(strftime('%s', 'now') AS INTEGER),
       CAST(strftime('%s', 'now') AS INTEGER)
FROM agent_subagents s
JOIN agents a
  ON a.tenant_id = s.tenant_id AND a.agent_id = s.subagent_id
LEFT JOIN agent_versions v
  ON v.tenant_id = a.tenant_id AND v.agent_id = a.agent_id AND v.version = 0
WHERE a.deleted_at IS NULL;

DROP TABLE IF EXISTS agent_subagents;
