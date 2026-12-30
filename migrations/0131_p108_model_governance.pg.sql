-- P1-08: provider-level rate/concurrency limits shared by chat and aux calls.
ALTER TABLE providers ADD COLUMN rate_limit_per_minute INTEGER NOT NULL DEFAULT 0;
ALTER TABLE providers ADD COLUMN max_concurrency INTEGER NOT NULL DEFAULT 0;
