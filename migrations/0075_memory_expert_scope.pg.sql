-- Retire the cross-user `scope='expert'` memory scope. Existing rows become
-- personal memory for their owner (or the tenant owner if they had no owner).
DELETE FROM memory_topic_atoms
 WHERE atom_id IN (SELECT atom_id FROM memory_atoms WHERE scope = 'expert');

DELETE FROM memory_topics
 WHERE topic_id NOT IN (SELECT DISTINCT topic_id FROM memory_topic_atoms);

UPDATE memory_atoms
   SET owner_id = COALESCE(
         NULLIF(owner_id, ''),
         (
           SELECT u.user_id FROM users u
            WHERE u.tenant_id = memory_atoms.tenant_id
              AND u.deleted_at IS NULL
            ORDER BY u.is_owner DESC, u.id
            LIMIT 1
         ),
         ''
       ),
       scope = 'user'
 WHERE scope = 'expert';
