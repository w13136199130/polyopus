-- Webhook sources and cron jobs become owner-scoped shareable resources with
-- explicit owner/groups/all visibility. Existing rows stay owner-only.
ALTER TABLE sources ADD COLUMN visibility TEXT NOT NULL DEFAULT 'owner';
ALTER TABLE cron_jobs ADD COLUMN visibility TEXT NOT NULL DEFAULT 'owner';
