-- Channels become user-owned resources with explicit owner/groups/all
-- visibility. Legacy channels inherit their backing source's creator, or the
-- tenant owner when no source row exists.
ALTER TABLE channels ADD COLUMN created_by TEXT NOT NULL DEFAULT '';
ALTER TABLE channels ADD COLUMN visibility TEXT NOT NULL DEFAULT 'owner';

UPDATE channels
   SET created_by = COALESCE(
     (
       SELECT s.created_by FROM sources s
        WHERE s.source_id = json_extract(channels.config_json, '$.source_id')
     ),
     (
       SELECT u.user_id FROM users u
        WHERE u.tenant_id = channels.tenant_id
          AND u.deleted_at IS NULL
        ORDER BY u.is_owner DESC, u.id
        LIMIT 1
     ),
     ''
   )
 WHERE created_by = '';
