-- P1-02: structured, revisioned Plan / PlanTask and per-revision executions.
CREATE TABLE IF NOT EXISTS plans (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id        TEXT NOT NULL,
  plan_id          TEXT NOT NULL UNIQUE,
  thread_id        TEXT NOT NULL,
  created_by       TEXT NOT NULL,
  current_revision INTEGER NOT NULL DEFAULT 1,
  status           TEXT NOT NULL DEFAULT 'pending_confirmation',
  created_at       INTEGER NOT NULL,
  updated_at       INTEGER NOT NULL,
  cancelled_at     INTEGER,
  UNIQUE (tenant_id, plan_id)
);
CREATE INDEX IF NOT EXISTS idx_plans_thread
  ON plans(tenant_id, thread_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS plan_revisions (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  plan_id       TEXT NOT NULL,
  revision      INTEGER NOT NULL,
  title         TEXT NOT NULL DEFAULT '',
  summary       TEXT NOT NULL DEFAULT '',
  budget_json   TEXT NOT NULL DEFAULT '{}',
  source_turn_id TEXT,
  created_by    TEXT NOT NULL,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  status        TEXT NOT NULL DEFAULT 'pending_confirmation',
  confirmed_by  TEXT,
  confirmed_at  INTEGER,
  UNIQUE (tenant_id, plan_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_plan_revisions_plan
  ON plan_revisions(tenant_id, plan_id, revision);

CREATE TABLE IF NOT EXISTS plan_tasks (
  id                     INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id              TEXT NOT NULL,
  plan_id                TEXT NOT NULL,
  revision               INTEGER NOT NULL,
  task_id                TEXT NOT NULL,
  seq                    INTEGER NOT NULL,
  description            TEXT NOT NULL,
  deps_json              TEXT NOT NULL DEFAULT '[]',
  assignee               TEXT NOT NULL DEFAULT '',
  acceptance_json        TEXT NOT NULL DEFAULT '[]',
  budget_json            TEXT NOT NULL DEFAULT '{}',
  expected_artifacts_json TEXT NOT NULL DEFAULT '[]',
  priority               INTEGER NOT NULL DEFAULT 0,
  status                 TEXT NOT NULL DEFAULT 'pending',
  execution_id           TEXT,
  turn_id                TEXT,
  run_id                 TEXT,
  result_json            TEXT,
  error_json             TEXT,
  artifacts_json         TEXT NOT NULL DEFAULT '[]',
  usage_json             TEXT NOT NULL DEFAULT '{}',
  started_at             INTEGER,
  ended_at               INTEGER,
  updated_at             INTEGER NOT NULL,
  UNIQUE (tenant_id, plan_id, revision, task_id)
);
CREATE INDEX IF NOT EXISTS idx_plan_tasks_rev
  ON plan_tasks(tenant_id, plan_id, revision, seq);
CREATE INDEX IF NOT EXISTS idx_plan_tasks_turn
  ON plan_tasks(tenant_id, turn_id);

CREATE TABLE IF NOT EXISTS plan_executions (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id    TEXT NOT NULL,
  execution_id TEXT NOT NULL UNIQUE,
  plan_id      TEXT NOT NULL,
  revision     INTEGER NOT NULL,
  thread_id    TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'queued',
  created_by   TEXT NOT NULL,
  created_at   INTEGER NOT NULL,
  updated_at   INTEGER NOT NULL,
  ended_at     INTEGER,
  UNIQUE (tenant_id, plan_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_plan_exec_status
  ON plan_executions(tenant_id, status, updated_at);

ALTER TABLE turns ADD COLUMN plan_id TEXT;
ALTER TABLE turns ADD COLUMN plan_revision INTEGER;
ALTER TABLE turns ADD COLUMN plan_task_id TEXT;
