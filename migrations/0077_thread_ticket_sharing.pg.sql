-- Conversations and tasks become owner-scoped shareable resources with
-- explicit owner/groups/all visibility. Existing rows stay owner-only.
ALTER TABLE threads ADD COLUMN visibility TEXT NOT NULL DEFAULT 'owner';
ALTER TABLE tickets ADD COLUMN visibility TEXT NOT NULL DEFAULT 'owner';
