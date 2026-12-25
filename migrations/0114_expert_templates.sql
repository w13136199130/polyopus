-- G-EXP-01: persistent expert template library.
CREATE TABLE IF NOT EXISTS expert_templates (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  template_id   TEXT NOT NULL UNIQUE,
  name          TEXT NOT NULL,
  version       TEXT NOT NULL,
  manifest_json TEXT NOT NULL,
  source        TEXT,
  installed_at  INTEGER NOT NULL
);
