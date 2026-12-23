-- O-09: intake trigger retry/backoff/dead-letter metadata.
ALTER TABLE triggers ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE triggers ADD COLUMN next_retry_at INTEGER;
ALTER TABLE triggers ADD COLUMN last_error TEXT NOT NULL DEFAULT "";
