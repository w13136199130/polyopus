-- v1.1 every expert ships with the built-in 通用子智能体.
-- New experts get it in agents.create_agent; this backfills existing rows once.
-- A user-created definition that already owns the slug wins (INSERT OR IGNORE).

INSERT INTO subagents (
  tenant_id, agent_id, subagent_id, name, description, emoji, color,
  instructions, model, source, catalog_id, enabled, created_at, updated_at
)
SELECT a.tenant_id, a.agent_id, 'general-purpose', '通用子智能体',
       '通用子 agent，用于复杂、多步骤、上下文独立的任务；主流程需要额外调查或分派时使用。',
       '🤖', '#E85075',
       '你是通用子智能体，用于复杂、多步骤、上下文独立的任务。
主智能体会在需要额外调查或并行处理时委派你。先确认目标、边界和可用资料，
再执行只读调查；需要写文件时先说明计划，等待主会话批准。
完成后用简洁中文返回：结论、依据（文件路径/行号）、未解决项。',
       NULL, 'catalog', 'general-purpose', 1,
       CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT),
       CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT)
FROM agents a
WHERE a.deleted_at IS NULL
ON CONFLICT DO NOTHING
;
