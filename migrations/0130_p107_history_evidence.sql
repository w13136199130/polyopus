-- P1-07: bounded, durable tool evidence and branch inheritance metadata.
CREATE TABLE IF NOT EXISTS tool_evidence (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  evidence_id    TEXT NOT NULL UNIQUE,
  tenant_id      TEXT NOT NULL,
  thread_id      TEXT NOT NULL,
  turn_id        TEXT NOT NULL,
  run_id         TEXT,
  tool_call_id   TEXT NOT NULL,
  tool_key       TEXT NOT NULL,
  args_hash      TEXT NOT NULL,
  args_preview   TEXT NOT NULL DEFAULT '',
  status         TEXT NOT NULL,
  result_summary TEXT NOT NULL DEFAULT '',
  refs_json      TEXT NOT NULL DEFAULT '{}',
  tokens         INTEGER NOT NULL DEFAULT 0,
  created_at     INTEGER NOT NULL,
  updated_at     INTEGER NOT NULL,
  UNIQUE (tenant_id, thread_id, tool_call_id)
);
CREATE INDEX IF NOT EXISTS idx_tool_evidence_thread
  ON tool_evidence(tenant_id, thread_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_tool_evidence_turn
  ON tool_evidence(tenant_id, thread_id, turn_id);

-- Threads inherit the source snapshot/attachment lineage and explicit warnings.
ALTER TABLE threads ADD COLUMN branch_meta_json TEXT NOT NULL DEFAULT '{}';
