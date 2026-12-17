-- Align the built-in 通用子智能体 with the PolyOpus theme (only untouched defaults).
UPDATE subagents
SET color = '#1677FF', updated_at = CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT)
WHERE catalog_id = 'general-purpose' AND color = '#E85075';
