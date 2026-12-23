-- O-24: optional model-generated proactive care with recorded provenance.
ALTER TABLE proactive_settings ADD COLUMN model_enabled INTEGER NOT NULL DEFAULT 1;
ALTER TABLE proactive_events ADD COLUMN generation_source TEXT NOT NULL DEFAULT 'template';
ALTER TABLE proactive_events ADD COLUMN generation_model TEXT;
