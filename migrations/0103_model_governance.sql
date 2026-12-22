-- LV2-05: model governance (preset sync markers, fallback chain, usage source).
ALTER TABLE models ADD COLUMN updated_by TEXT;
ALTER TABLE models ADD COLUMN preset_key TEXT;
ALTER TABLE providers ADD COLUMN fallback_chain_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE usage_ledger ADD COLUMN source TEXT NOT NULL DEFAULT 'chat';
