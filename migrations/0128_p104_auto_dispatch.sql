-- P1-04: opt-in automatic dispatch decisions, Plan tasks executed by durable
-- subagents, and per-child budgets.
ALTER TABLE plans ADD COLUMN origin TEXT NOT NULL DEFAULT 'user';
ALTER TABLE plan_tasks ADD COLUMN executor TEXT NOT NULL DEFAULT 'main';
ALTER TABLE plan_tasks ADD COLUMN subagent_id TEXT;
ALTER TABLE plan_tasks ADD COLUMN subagent_run_id TEXT;
ALTER TABLE subagent_runs ADD COLUMN budget_json TEXT NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS orchestration_decisions (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id        TEXT NOT NULL,
  decision_id      TEXT NOT NULL UNIQUE,
  thread_id        TEXT NOT NULL,
  turn_id          TEXT,
  run_id           TEXT,
  mode             TEXT NOT NULL,
  decision         TEXT NOT NULL,
  reason           TEXT NOT NULL DEFAULT '',
  candidates_json  TEXT NOT NULL DEFAULT '[]',
  kept_json        TEXT NOT NULL DEFAULT '[]',
  dropped_json     TEXT NOT NULL DEFAULT '[]',
  plan_id          TEXT,
  execution_id     TEXT,
  budget_json      TEXT NOT NULL DEFAULT '{}',
  detail_json      TEXT NOT NULL DEFAULT '{}',
  created_at       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orch_dec_thread
  ON orchestration_decisions(tenant_id, thread_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_plan_tasks_subagent
  ON plan_tasks(tenant_id, subagent_id);
