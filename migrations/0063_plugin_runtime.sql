-- D3 plugin runtime: a plugin is a signed MCP server descriptor.
-- v1 manifests stay registered-only (runtime_kind='none'); v2 discovers tools
-- at install time and caches them in plugin_tools.
ALTER TABLE plugins ADD COLUMN runtime_kind TEXT NOT NULL DEFAULT 'none';
ALTER TABLE plugins ADD COLUMN discovered_at INTEGER;
ALTER TABLE plugins ADD COLUMN last_error TEXT;

CREATE TABLE IF NOT EXISTS plugin_tools (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  plugin_id     TEXT NOT NULL,
  tool_name     TEXT NOT NULL,
  tool_key      TEXT NOT NULL UNIQUE,
  wire_name     TEXT NOT NULL,
  description   TEXT NOT NULL DEFAULT '',
  input_schema_json TEXT NOT NULL DEFAULT '{}',
  enabled       INTEGER NOT NULL DEFAULT 1,
  discovered_at INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, plugin_id, tool_name)
);

CREATE INDEX IF NOT EXISTS idx_plugin_tools_plugin
  ON plugin_tools(tenant_id, plugin_id, enabled);
