-- P0-01: an approval belongs to one concrete tool call.
-- Previously UNIQUE(run_id, step_idx) made a child's second approval in the
-- same model round collide with the already-resolved first approval. Keep the
-- historical rows addressable, then key new approvals by the provider call id.
CREATE TABLE approvals_new (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  approval_id   TEXT NOT NULL UNIQUE,
  turn_id       TEXT NOT NULL,
  run_id        TEXT NOT NULL,
  step_idx      INTEGER NOT NULL,
  call_id       TEXT NOT NULL DEFAULT '',
  args_sha256   TEXT NOT NULL DEFAULT '',
  request_json  TEXT NOT NULL,
  decisions_json TEXT,
  status        TEXT NOT NULL, -- pending|approved|denied|expired
  expires_at    INTEGER,
  created_at    INTEGER NOT NULL,
  resolved_at   INTEGER,
  UNIQUE (run_id, call_id)
);

INSERT INTO approvals_new (
  tenant_id, approval_id, turn_id, run_id, step_idx, call_id,
  args_sha256, request_json, decisions_json, status, expires_at,
  created_at, resolved_at
)
SELECT
  tenant_id, approval_id, turn_id, run_id, step_idx,
  'legacy:' || approval_id, '',
  request_json, decisions_json, status, expires_at, created_at, resolved_at
FROM approvals
ORDER BY id;

DROP TABLE approvals;

ALTER TABLE approvals_new RENAME TO approvals;

CREATE INDEX idx_approvals_pending ON approvals(tenant_id, status, expires_at);
CREATE INDEX idx_approvals_call ON approvals(run_id, call_id);
