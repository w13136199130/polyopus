-- LV1-05: orphan async tool call recovery metadata (executor owner + heartbeat).
ALTER TABLE tool_calls ADD COLUMN executor_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tool_calls ADD COLUMN heartbeat_at INTEGER;
