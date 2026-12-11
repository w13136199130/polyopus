-- Per-user permission snapshot + expert-count limit (admin user drawer).
-- permissions_json NULL = inherit the assigned role(s); a list = explicit
-- effective permissions (role changes no longer rewrite this user).
ALTER TABLE users ADD COLUMN permissions_json TEXT;
ALTER TABLE users ADD COLUMN max_agents INTEGER;
