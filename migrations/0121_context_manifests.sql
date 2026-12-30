-- P0-04: immutable manifest of the exact context sent to each model request.
-- The panel reads these rows instead of recomputing live context; approval
-- resume uses the pause checkpoint + manifest provenance to restore the
-- pre-approval input instead of rebuilding it from current settings.
CREATE TABLE context_manifests (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id         TEXT NOT NULL,
  manifest_id       TEXT NOT NULL UNIQUE,
  thread_id         TEXT NOT NULL,
  turn_id           TEXT NOT NULL DEFAULT '',
  run_id            TEXT NOT NULL DEFAULT '',
  round             INTEGER NOT NULL DEFAULT 0,
  kind              TEXT NOT NULL DEFAULT 'chat',
  requested_model   TEXT NOT NULL DEFAULT '',
  model             TEXT NOT NULL DEFAULT '',
  provider          TEXT NOT NULL DEFAULT '',
  caps_json         TEXT NOT NULL DEFAULT '',
  settings_hash     TEXT NOT NULL DEFAULT '',
  capabilities_hash TEXT NOT NULL DEFAULT '',
  parent_manifest_id TEXT NOT NULL DEFAULT '',
  context_hash      TEXT NOT NULL DEFAULT '',
  request_hash      TEXT NOT NULL DEFAULT '',
  tools_hash        TEXT NOT NULL DEFAULT '',
  tools_tokens      INTEGER NOT NULL DEFAULT 0,
  window_tokens     INTEGER NOT NULL DEFAULT 0,
  input_budget      INTEGER NOT NULL DEFAULT 0,
  output_reserve    INTEGER NOT NULL DEFAULT 0,
  output_limit      INTEGER NOT NULL DEFAULT 0,
  wire_input_tokens INTEGER NOT NULL DEFAULT 0,
  segments_json     TEXT NOT NULL DEFAULT '[]',
  dropped_json      TEXT NOT NULL DEFAULT '[]',
  message_refs_json TEXT NOT NULL DEFAULT '[]',
  notice            TEXT NOT NULL DEFAULT '',
  degraded_reason   TEXT NOT NULL DEFAULT '',
  created_at        INTEGER NOT NULL
);
CREATE INDEX idx_ctx_manifest_thread
  ON context_manifests(tenant_id, thread_id, turn_id, round, id);
