-- D-07: non-secret OAuth/connection metadata for connector instances and
-- OAuth state flow context (PKCE redirect/scopes/owner). Tokens stay encrypted
-- in connector_instances.config_enc.
ALTER TABLE connector_instances ADD COLUMN auth_authorized_at INTEGER;
ALTER TABLE connector_instances ADD COLUMN auth_expires_at INTEGER;
ALTER TABLE connector_instances ADD COLUMN auth_scopes TEXT NOT NULL DEFAULT '';
ALTER TABLE connector_instances ADD COLUMN auth_account TEXT NOT NULL DEFAULT '';
ALTER TABLE connector_instances ADD COLUMN last_error TEXT NOT NULL DEFAULT '';
ALTER TABLE connector_instances ADD COLUMN last_refresh_at INTEGER;
ALTER TABLE connector_instances ADD COLUMN last_discover_at INTEGER;
ALTER TABLE connector_oauth_states ADD COLUMN owner_id TEXT NOT NULL DEFAULT '';
ALTER TABLE connector_oauth_states ADD COLUMN redirect_uri TEXT NOT NULL DEFAULT '';
ALTER TABLE connector_oauth_states ADD COLUMN scopes TEXT NOT NULL DEFAULT '';
