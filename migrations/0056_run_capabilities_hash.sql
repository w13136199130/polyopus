-- CAP-11: every run records the capability manifest hash it executed with.
-- Nullable so existing runs and pre-CAP-08 fixtures keep working.

ALTER TABLE runs ADD COLUMN capabilities_hash TEXT;
