-- O-01 (LV3-01): per-claim fencing token for run leases.
ALTER TABLE runs ADD COLUMN lease_token TEXT;
