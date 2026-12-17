-- Persistent login lockout state keyed by tenant and normalized username.
-- Stored in SQLite so failures survive process restarts and are shared across
-- multiple API workers.
CREATE TABLE IF NOT EXISTS login_lockouts (
  tenant_id        TEXT NOT NULL,
  username_key     TEXT NOT NULL,
  failed_attempts  INTEGER NOT NULL DEFAULT 0,
  locked_until     INTEGER,
  updated_at       INTEGER NOT NULL,
  PRIMARY KEY (tenant_id, username_key)
);

CREATE INDEX IF NOT EXISTS idx_login_lockouts_until
  ON login_lockouts(locked_until);
