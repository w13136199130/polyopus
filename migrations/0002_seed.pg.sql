-- M0-09: default tenant. Idempotent; safe to re-run.
INSERT INTO tenants (tenant_id, name, status, plan, created_at, updated_at)
SELECT 'default', 'Default', 'active', 'free',
       CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT),
       CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT)
WHERE NOT EXISTS (SELECT 1 FROM tenants WHERE tenant_id = 'default');
