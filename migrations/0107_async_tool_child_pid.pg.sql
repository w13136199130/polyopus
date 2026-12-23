-- O-08: record the async tool child process pid for orphan cleanup.
ALTER TABLE tool_calls ADD COLUMN child_pid INTEGER;
