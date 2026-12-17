-- v1.1 optional model-based memory extraction (empty = rule extractor).
ALTER TABLE memory_settings ADD COLUMN extractor_model TEXT NOT NULL DEFAULT '';
