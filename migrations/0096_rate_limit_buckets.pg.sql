-- LV1-04: shared token buckets for outbound connector rate limits across
-- worker processes (default single-process mode uses in-memory storage).
CREATE TABLE IF NOT EXISTS rate_limit_buckets (
  tenant_id  TEXT NOT NULL,
  bucket_key TEXT NOT NULL,
  tokens     REAL NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (tenant_id, bucket_key)
);
