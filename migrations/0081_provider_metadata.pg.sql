-- Provider drawer metadata: default model used by connection tests and note.
ALTER TABLE providers ADD COLUMN note TEXT NOT NULL DEFAULT '';
ALTER TABLE providers ADD COLUMN default_model TEXT;
