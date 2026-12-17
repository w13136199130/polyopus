-- P1-03 single-leader lease for periodic background workers.
CREATE TABLE IF NOT EXISTS worker_leases (
  name          TEXT PRIMARY KEY,
  owner         TEXT NOT NULL,
  lease_until   INTEGER NOT NULL,
  heartbeat_at  INTEGER NOT NULL
);
