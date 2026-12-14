-- Memory topics are user projections over owned atoms. Legacy topics were
-- tenant+agent scoped and are rebuildable, so drop them and recreate the
-- table with owner_id and a per-owner unique title.
CREATE TABLE memory_topics_new (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  topic_id      TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  owner_id      TEXT NOT NULL DEFAULT '',
  agent_id      TEXT NOT NULL DEFAULT '',
  title         TEXT NOT NULL,
  summary       TEXT NOT NULL DEFAULT '',
  kind          TEXT NOT NULL DEFAULT 'fact',
  atom_count    INTEGER NOT NULL DEFAULT 0,
  confidence    REAL NOT NULL DEFAULT 0,
  status        TEXT NOT NULL DEFAULT 'active',
  built_at      INTEGER NOT NULL,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, owner_id, agent_id, title)
);
DROP TABLE memory_topics;
ALTER TABLE memory_topics_new RENAME TO memory_topics;
CREATE INDEX idx_memory_topics_scope
  ON memory_topics(tenant_id, owner_id, agent_id, status);
DELETE FROM memory_topic_atoms;
