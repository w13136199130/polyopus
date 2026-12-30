-- P0-03: per model-attempt accounting + persisted finish reason.
-- Existing rows are historical aggregates; defaults keep them readable.
ALTER TABLE usage_ledger ADD COLUMN run_id TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_ledger ADD COLUMN round INTEGER NOT NULL DEFAULT 0;
ALTER TABLE usage_ledger ADD COLUMN attempt INTEGER NOT NULL DEFAULT 1;
ALTER TABLE usage_ledger ADD COLUMN requested_model TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_ledger ADD COLUMN finish_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_ledger ADD COLUMN attempt_status TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_ledger ADD COLUMN caps_json TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_ledger ADD COLUMN duration_ms INTEGER NOT NULL DEFAULT 0;

ALTER TABLE messages ADD COLUMN finish_reason TEXT NOT NULL DEFAULT '';
