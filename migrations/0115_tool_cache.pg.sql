-- G-CAP-02: shared tool result cache (multi-instance, TTL bounded).
CREATE TABLE IF NOT EXISTS tool_cache (
  tenant_id   TEXT NOT NULL,
  cache_key   TEXT NOT NULL,
  value_json  TEXT NOT NULL,
  size_bytes  INTEGER NOT NULL,
  expires_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL,
  PRIMARY KEY (tenant_id, cache_key)
);
CREATE INDEX IF NOT EXISTS idx_tool_cache_expiry
  ON tool_cache(tenant_id, expires_at);
