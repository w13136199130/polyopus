-- LV4-01: durable team supervisor runs, plan tasks and dependencies.
CREATE TABLE IF NOT EXISTS team_runs (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  run_id        TEXT NOT NULL UNIQUE,
  team_id       TEXT NOT NULL REFERENCES teams(team_id),
  room_thread_id TEXT NOT NULL,
  task          TEXT NOT NULL,
  mode          TEXT NOT NULL,       -- parallel_fanout|supervisor
  planner       TEXT NOT NULL,       -- none|caller|lead|fallback
  state         TEXT NOT NULL,       -- planning|planned|running|completed|degraded|failed|cancelled
  plan_json     TEXT NOT NULL DEFAULT '{}',
  budget_json   TEXT NOT NULL DEFAULT '{}',
  usage_json    TEXT NOT NULL DEFAULT '{}',
  fallback_reason TEXT NOT NULL DEFAULT '',
  created_by    TEXT NOT NULL,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  ended_at      INTEGER,
  UNIQUE (tenant_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_team_runs_team
  ON team_runs(tenant_id, team_id, created_at DESC);
ALTER TABLE delegations ADD COLUMN task_id TEXT NOT NULL DEFAULT '';
ALTER TABLE delegations ADD COLUMN depends_on_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE delegations ADD COLUMN priority INTEGER NOT NULL DEFAULT 0;
