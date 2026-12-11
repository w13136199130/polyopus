-- Per-user task ownership + explicit assignment. Existing manual tickets
-- already carry the creator in actor_json, so backfill from there; system /
-- external-actor tickets keep a NULL owner and are visible only to admins.
ALTER TABLE tickets ADD COLUMN owner_id TEXT;
ALTER TABLE tickets ADD COLUMN assignee_id TEXT;
UPDATE tickets
   SET owner_id = json_extract(actor_json, '$.id')
 WHERE owner_id IS NULL
   AND json_extract(actor_json, '$.kind') = 'user'
   AND EXISTS (
     SELECT 1 FROM users u
      WHERE u.tenant_id = tickets.tenant_id
        AND u.user_id = json_extract(tickets.actor_json, '$.id')
        AND u.deleted_at IS NULL
   );
-- External/source actor ids are not users: keep those tickets unowned so
-- admins see them as system work instead of hiding them from everyone.
UPDATE tickets
   SET owner_id = NULL
 WHERE owner_id IS NOT NULL
   AND NOT EXISTS (
     SELECT 1 FROM users u
      WHERE u.tenant_id = tickets.tenant_id
        AND u.user_id = tickets.owner_id
        AND u.deleted_at IS NULL
   );
CREATE INDEX idx_tickets_owner
  ON tickets(tenant_id, owner_id, updated_at DESC);
CREATE INDEX idx_tickets_assignee
  ON tickets(tenant_id, assignee_id, updated_at DESC);
