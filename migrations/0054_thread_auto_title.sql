-- Backfill sidebar titles for conversations that already have a first user
-- message but still carry the placeholder title.
UPDATE threads
SET title = (
  SELECT substr(
    trim(replace(replace(m.content, char(13), ' '), char(10), ' ')),
    1, 30
  )
  FROM messages m
  WHERE m.tenant_id = threads.tenant_id
    AND m.thread_id = threads.thread_id
    AND m.role = 'user'
    AND m.deleted_at IS NULL
  ORDER BY m.seq
  LIMIT 1
)
WHERE (title IS NULL OR trim(title) = '' OR title = '新对话')
  AND EXISTS (
    SELECT 1 FROM messages m
    WHERE m.tenant_id = threads.tenant_id
      AND m.thread_id = threads.thread_id
      AND m.role = 'user'
      AND m.deleted_at IS NULL
  );
