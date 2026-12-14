-- Sources and cron jobs predate ownership: any member with source/cron
-- permissions could see and mutate everyone else's rows. Attribute legacy
-- rows to the tenant owner (or the earliest active user) so owner-scoped
-- reads do not hide existing automation from the person who configured it.
ALTER TABLE sources ADD COLUMN created_by TEXT NOT NULL DEFAULT '';
UPDATE sources
   SET created_by = (
     SELECT u.user_id FROM users u
      WHERE u.tenant_id = sources.tenant_id
        AND u.deleted_at IS NULL
      ORDER BY u.is_owner DESC, u.id
      LIMIT 1
   )
 WHERE created_by = '';
CREATE INDEX idx_sources_owner ON sources(tenant_id, created_by);

-- A cron job owns a hidden kind='schedule' source; inherit that source's
-- owner first so the job and its backing source stay together.
ALTER TABLE cron_jobs ADD COLUMN created_by TEXT NOT NULL DEFAULT '';
UPDATE cron_jobs
   SET created_by = COALESCE(
     (
       SELECT s.created_by FROM sources s
        WHERE s.source_id = json_extract(cron_jobs.payload_json, '$.source_id')
     ),
     (
       SELECT u.user_id FROM users u
        WHERE u.tenant_id = cron_jobs.tenant_id
          AND u.deleted_at IS NULL
        ORDER BY u.is_owner DESC, u.id
        LIMIT 1
     ),
     ''
   )
 WHERE created_by = '';
CREATE INDEX idx_cron_jobs_owner ON cron_jobs(tenant_id, created_by);
