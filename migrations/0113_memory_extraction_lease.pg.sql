-- D-09: memory extraction job lease/checkpoint + candidate TTL.
ALTER TABLE memory_extraction_jobs ADD COLUMN lease_until INTEGER NOT NULL DEFAULT 0;
ALTER TABLE memory_extraction_jobs ADD COLUMN lease_owner TEXT NOT NULL DEFAULT '';
ALTER TABLE memory_extraction_jobs ADD COLUMN checkpoint_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE memory_atoms ADD COLUMN expires_at INTEGER;
UPDATE memory_atoms
   SET expires_at = created_at + 2592000
 WHERE status = 'candidate' AND expires_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_memory_atoms_candidate_expiry
  ON memory_atoms(tenant_id, status, expires_at);
