-- O-13: tool idempotency ledger (intent/result) for crash-safe tool batches.
CREATE TABLE IF NOT EXISTS tool_ledger (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  run_id        TEXT NOT NULL,
  tool_round    INTEGER NOT NULL,
  call_id       TEXT NOT NULL,
  tool_key      TEXT NOT NULL,
  args_hash     TEXT NOT NULL DEFAULT '',
  status        TEXT NOT NULL DEFAULT 'intent', -- intent|completed|failed|timeout|refused
  result_json   TEXT,
  error_code    TEXT,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, run_id, tool_round, call_id)
);
CREATE INDEX IF NOT EXISTS idx_tool_ledger_run
  ON tool_ledger(tenant_id, run_id, status);
