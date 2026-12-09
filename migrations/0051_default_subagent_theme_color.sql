-- Align the built-in 通用子智能体 with the PolyOpus theme (only untouched defaults).
UPDATE subagents
SET color = '#1677FF', updated_at = CAST(strftime('%s', 'now') AS INTEGER)
WHERE catalog_id = 'general-purpose' AND color = '#E85075';
