-- CAP-20a: memory ownership migration.
-- 1) add owner_id/scope; 2) attribute atoms through evidence.thread_id;
-- 3) preserve un-attributable rows in a backup table, then delete them.

ALTER TABLE memory_atoms ADD COLUMN owner_id TEXT;
ALTER TABLE memory_atoms ADD COLUMN scope TEXT NOT NULL DEFAULT 'user';

UPDATE memory_atoms
SET owner_id = (
  SELECT t.owner_id
  FROM threads t
  WHERE t.thread_id = (memory_atoms.evidence_json::jsonb ->> 'thread_id')
)
WHERE owner_id IS NULL
  AND pg_input_is_valid(evidence_json, 'jsonb')
  AND (evidence_json::jsonb ->> 'thread_id') IS NOT NULL;

CREATE TABLE IF NOT EXISTS memory_atoms_legacy_backup AS
SELECT * FROM memory_atoms WHERE FALSE;

INSERT INTO memory_atoms_legacy_backup
SELECT * FROM memory_atoms
WHERE owner_id IS NULL
   OR owner_id = ''
   OR owner_id = 'system'
   OR agent_id = '*';

DELETE FROM memory_atoms
WHERE owner_id IS NULL
   OR owner_id = ''
   OR owner_id = 'system'
   OR agent_id = '*';

CREATE INDEX IF NOT EXISTS idx_memory_owner
  ON memory_atoms(tenant_id, owner_id, agent_id, status);
