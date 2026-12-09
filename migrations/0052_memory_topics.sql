-- v1.1 memory tree: topic clusters over active atoms + a summary per topic.
CREATE TABLE IF NOT EXISTS memory_topics (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  topic_id      TEXT NOT NULL UNIQUE,
  tenant_id     TEXT NOT NULL,
  agent_id      TEXT NOT NULL DEFAULT '',
  title         TEXT NOT NULL,
  summary       TEXT NOT NULL DEFAULT '',
  kind          TEXT NOT NULL DEFAULT 'fact',
  atom_count    INTEGER NOT NULL DEFAULT 0,
  confidence    REAL NOT NULL DEFAULT 0,
  status        TEXT NOT NULL DEFAULT 'active', -- active|archived
  built_at      INTEGER NOT NULL,
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, agent_id, title)
);

CREATE INDEX IF NOT EXISTS idx_memory_topics_scope
  ON memory_topics(tenant_id, agent_id, status);

CREATE TABLE IF NOT EXISTS memory_topic_atoms (
  topic_id      TEXT NOT NULL,
  atom_id       TEXT NOT NULL,
  tenant_id     TEXT NOT NULL,
  created_at    INTEGER NOT NULL,
  PRIMARY KEY (topic_id, atom_id)
);

CREATE INDEX IF NOT EXISTS idx_memory_topic_atoms_atom
  ON memory_topic_atoms(tenant_id, atom_id);
