-- P1-11: unified logical Document and per-view references.
CREATE TABLE IF NOT EXISTS documents (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id   TEXT NOT NULL,
  document_id TEXT NOT NULL UNIQUE,
  sha256      TEXT NOT NULL,
  size        INTEGER NOT NULL DEFAULT 0,
  mime        TEXT NOT NULL DEFAULT '',
  filename    TEXT NOT NULL DEFAULT '',
  blob_kind   TEXT NOT NULL DEFAULT '',
  blob_key    TEXT NOT NULL DEFAULT '',
  created_by  TEXT NOT NULL DEFAULT '',
  created_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_tenant_sha
  ON documents(tenant_id, sha256);

CREATE TABLE IF NOT EXISTS document_refs (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id     TEXT NOT NULL,
  document_id   TEXT NOT NULL,
  kind          TEXT NOT NULL,
  view_id       TEXT NOT NULL,
  path          TEXT NOT NULL DEFAULT '',
  filename      TEXT NOT NULL DEFAULT '',
  metadata_json TEXT NOT NULL DEFAULT '{}',
  created_at    INTEGER NOT NULL,
  updated_at    INTEGER NOT NULL,
  UNIQUE (tenant_id, kind, view_id)
);
CREATE INDEX IF NOT EXISTS idx_document_refs_doc
  ON document_refs(tenant_id, document_id);
