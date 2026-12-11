-- Per-user default expert: an existing published expert the user starts with.
-- NULL = no preselected expert (the chat page falls back to "no expert").
ALTER TABLE users ADD COLUMN default_agent_id TEXT;
