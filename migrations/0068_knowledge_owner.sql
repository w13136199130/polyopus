-- Legacy knowledge bases predate created_by; attribute them to the tenant's
-- owner/admin so owner-scoped reads do not hide existing data from everyone.
UPDATE knowledge_bases
   SET created_by = (
     SELECT u.user_id FROM users u
      WHERE u.tenant_id = knowledge_bases.tenant_id
        AND u.deleted_at IS NULL
      ORDER BY u.is_owner DESC, u.id
      LIMIT 1
   )
 WHERE created_by IS NULL;
