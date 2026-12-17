-- Role defaults for resource policy. NULL/empty means unrestricted; a user
-- override (users.max_agents or an explicit user token quota) wins over the
-- role value. Allowed backend types/roots are intersected with storage config
-- at agent create/update time.
ALTER TABLE roles ADD COLUMN max_agents INTEGER;
ALTER TABLE roles ADD COLUMN monthly_token_limit INTEGER;
ALTER TABLE roles ADD COLUMN allowed_backend_types TEXT;
ALTER TABLE roles ADD COLUMN storage_roots TEXT;
