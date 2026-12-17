-- CAP-12: materialise the legacy default-open tool set for existing experts.
-- New experts get explicit baseline rows in create_agent; this migration
-- preserves "upgrade behaviour = before behaviour" for everyone else.

INSERT INTO tool_settings (tenant_id, agent_id, tool_key, enabled, updated_at)
SELECT a.tenant_id, a.agent_id, t.tool_key, t.enabled_global,
       CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT)
FROM agents a
CROSS JOIN tools t
WHERE a.deleted_at IS NULL
  AND NOT EXISTS (
    SELECT 1 FROM tool_settings s
    WHERE s.tenant_id = a.tenant_id AND s.agent_id = a.agent_id
  );
