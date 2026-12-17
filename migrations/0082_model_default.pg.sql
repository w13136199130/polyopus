-- Explicit preferred/default chat model (starred in the model pool).
ALTER TABLE models ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0;
