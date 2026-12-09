-- CAP-15a: per-subagent capability profile (tools/skills/knowledge/memory).
-- Null keeps the legacy "inherit the parent's safe default" behaviour.

ALTER TABLE subagents ADD COLUMN capabilities_json TEXT;
