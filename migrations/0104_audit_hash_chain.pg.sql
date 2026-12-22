-- LV3-04: tamper-evident audit hash chain.
ALTER TABLE audit_log ADD COLUMN prev_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE audit_log ADD COLUMN entry_hash TEXT NOT NULL DEFAULT '';
CREATE TABLE audit_chain_heads (
  tenant_id     TEXT PRIMARY KEY,
  entry_hash    TEXT NOT NULL,
  updated_at    INTEGER NOT NULL
);
