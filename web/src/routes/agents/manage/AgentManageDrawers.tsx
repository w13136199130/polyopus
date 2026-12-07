/** Dedicated per-expert management drawers, opened from the card ⋯ menu. */

import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { Button, Drawer, Empty, Loading } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import type { AgentRow, AgentToolBinding, Skill } from "@/lib/api/wire";
import { useAgents, useAgentSubagents, useSetAgentSubagents } from "@/features/agents/api";
import { useAgentTools, useSetAgentTools } from "@/features/tools/api";
import {
  useAgentSkills,
  useSetAgentSkills,
  useSkillCatalog,
} from "@/features/skills/api";
import styles from "../AgentsPage.module.css";

export type AgentManagePanel =
  | "skills" | "subagents" | "tools"
  | "plugins" | "mbti" | "memory" | "channels";

interface PanelProps {
  agent: AgentRow;
  onClose: () => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}

function SkillsPanel({ agent, onClose, onNotice, onError }: PanelProps) {
  const canWrite = useCan("agent:write");
  const skillsQuery = useAgentSkills(agent.agentId);
  const catalogQuery = useSkillCatalog();
  const save = useSetAgentSkills(agent.agentId);
  const [draft, setDraft] = useState<string[]>([]);

  useEffect(() => {
    if (skillsQuery.data?.items) {
      setDraft(skillsQuery.data.items.map((item) => item.skillId));
    }
  }, [skillsQuery.data]);

  const groups = useMemo(() => {
    const map = new Map<string, Skill[]>();
    const catalog = catalogQuery.data?.items ?? [];
    for (const skill of catalog) {
      const key = skill.packName || "技能包";
      map.set(key, [...(map.get(key) ?? []), skill]);
    }
    return [...map.entries()];
  }, [catalogQuery.data]);

  async function saveSkills() {
    try {
      await save.mutateAsync(draft);
      onNotice("已保存技能装配");
    } catch (err) {
      onError(err instanceof Error ? err.message : "保存失败");
    }
  }

  return (
    <Drawer
      open
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={`技能 · ${agent.name}`}
      description="装配到该专家的技能；发布后进入版本快照。"
      width={640}
      footer={(
        <>
          <span className={styles.muted}>已装配 {draft.length} 个技能</span>
          <span className={styles.spacer} />
          <Button
            data-testid="agent-skills-save"
            disabled={!canWrite}
            loading={save.isPending}
            onClick={() => void saveSkills()}
          >
            保存装配
          </Button>
        </>
      )}
    >
      <div data-testid="agent-section-skills">
        {skillsQuery.isLoading || catalogQuery.isLoading ? (
          <Loading label="载入技能…" />
        ) : groups.length === 0 ? (
          <Empty title="技能库为空" hint="先到技能包页创建或安装技能。" />
        ) : (
          groups.map(([packName, items]) => (
            <section key={packName} className={styles.manageGroup}>
              <h3>{packName}</h3>
              {items.map((skill) => (
                <label key={skill.skillId} className={styles.skillRow}>
                  <input
                    type="checkbox"
                    data-testid="agent-skill-check"
                    checked={draft.includes(skill.skillId)}
                    disabled={!canWrite || (
                      skill.enabled === false && !draft.includes(skill.skillId)
                    )}
                    onChange={(event) => setDraft((prev) => (
                      event.target.checked
                        ? [...prev, skill.skillId]
                        : prev.filter((id) => id !== skill.skillId)
                    ))}
                  />
                  <span className={styles.fileName}>
                    <b>{skill.emoji || "✦"} {skill.name}</b>
                    <small>
                      {skill.description || skill.path}
                      {skill.enabled === false ? " · 已停用" : ""}
                    </small>
                  </span>
                </label>
              ))}
            </section>
          ))
        )}
      </div>
    </Drawer>
  );
}


function ToolsPanel({ agent, onClose, onNotice, onError }: PanelProps) {
  const canWrite = useCan("agent:write");
  const toolsQuery = useAgentTools(agent.agentId);
  const save = useSetAgentTools(agent.agentId);
  const [draft, setDraft] = useState<AgentToolBinding[]>([]);

  useEffect(() => {
    if (toolsQuery.data?.items) setDraft(toolsQuery.data.items);
  }, [toolsQuery.data]);

  async function saveTools() {
    try {
      await save.mutateAsync(
        draft.map((item) => ({ toolKey: item.toolKey, enabled: item.enabled })),
      );
      onNotice("已保存工具设置");
    } catch (err) {
      onError(err instanceof Error ? err.message : "保存失败");
    }
  }

  return (
    <Drawer
      open
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={`工具 · ${agent.name}`}
      description="关闭后模型无法调用该内置工具；系统必需工具不可关闭。"
      width={640}
      footer={(
        <>
          <span className={styles.spacer} />
          <Button
            data-testid="agent-save-tools"
            disabled={!canWrite}
            loading={save.isPending}
            onClick={() => void saveTools()}
          >
            保存工具设置
          </Button>
        </>
      )}
    >
      <div data-testid="agent-section-tools">
        {toolsQuery.isLoading ? (
          <Loading label="载入工具…" />
        ) : draft.length === 0 ? (
          <Empty title="没有可配置的内置工具" />
        ) : (
          draft.map((item) => (
            <div key={item.toolKey} className={styles.toolRow}>
              <span>{item.toolKey}</span>
              <label className={styles.toggleRow}>
                <input
                  type="checkbox"
                  data-testid="agent-tool-toggle"
                  checked={item.enabled}
                  disabled={!canWrite}
                  onChange={(event) => setDraft((rows) => rows.map((row) => (
                    row.toolKey === item.toolKey
                      ? { ...row, enabled: event.target.checked }
                      : row
                  )))}
                />
                启用
              </label>
            </div>
          ))
        )}
      </div>
    </Drawer>
  );
}

function SubagentsPanel({ agent, onClose, onNotice, onError }: PanelProps) {
  const canWrite = useCan("agent:write");
  const agentsQuery = useAgents();
  const subagentsQuery = useAgentSubagents(agent.agentId);
  const save = useSetAgentSubagents(agent.agentId);
  const [draft, setDraft] = useState<string[]>([]);

  useEffect(() => {
    if (subagentsQuery.data?.items) {
      setDraft(subagentsQuery.data.items.map((item) => item.agentId));
    }
  }, [subagentsQuery.data]);

  const candidates = (agentsQuery.data?.items ?? []).filter(
    (item) => item.agentId !== agent.agentId && item.status === "published",
  );

  async function saveSubagents() {
    try {
      await save.mutateAsync(draft);
      onNotice("已保存子智能体默认配置");
    } catch (err) {
      onError(err instanceof Error ? err.message : "保存失败");
    }
  }

  return (
    <Drawer
      open
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={`子智能体 · ${agent.name}`}
      description="只能选择已发布的其他专家，最多 8 个；新会话默认继承。"
      width={640}
      footer={(
        <>
          <span className={styles.spacer} />
          <Button
            data-testid="agent-save-subagents"
            disabled={!canWrite}
            loading={save.isPending}
            onClick={() => void saveSubagents()}
          >
            保存子智能体
          </Button>
        </>
      )}
    >
      <div data-testid="agent-section-subagents">
        {subagentsQuery.isLoading || agentsQuery.isLoading ? (
          <Loading label="载入子智能体…" />
        ) : candidates.length === 0 ? (
          <Empty title="没有可选的已发布专家" hint="先发布另一个专家。" />
        ) : (
          candidates.map((item) => (
            <label key={item.agentId} className={styles.skillRow}>
              <input
                type="checkbox"
                data-testid="agent-subagent-option"
                checked={draft.includes(item.agentId)}
                disabled={!canWrite}
                onChange={(event) => setDraft((prev) => (
                  event.target.checked
                    ? [...prev, item.agentId]
                    : prev.filter((id) => id !== item.agentId)
                ))}
              />
              <span className={styles.fileName}>
                <b>{item.name}</b>
                <small>{item.description || item.agentId}</small>
              </span>
            </label>
          ))
        )}
      </div>
    </Drawer>
  );
}

const INFO: Record<string, { title: string; detail: string; href: string; action: string }> = {
  plugins: {
    title: "插件",
    detail: "插件由实例统一安装和授权；专家访问哪些插件由插件管理中的实例配置决定。",
    href: "/admin?tab=plugins",
    action: "打开插件管理",
  },
  mbti: {
    title: "MBTI",
    detail: "人格偏好是用户级设置，会作为表达风格注入专家上下文，不是单个专家的配置。",
    href: "/personalization?tab=mbti",
    action: "设置 MBTI 偏好",
  },
  memory: {
    title: "记忆",
    detail: "记忆是用户级长期信息；专家在对话中通过记忆工具读取，不能单独关闭。",
    href: "/personalization?tab=memory",
    action: "打开记忆设置",
  },
  channels: {
    title: "通道",
    detail: "通道是实例级入口；专家的回复会通过当前会话所属通道发送。",
    href: "/channels",
    action: "打开通道管理",
  },
};

function InfoPanel({
  agent, panel, onClose,
}: PanelProps & { panel: keyof typeof INFO }) {
  const info = INFO[panel];
  return (
    <Drawer
      open
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={`${info.title} · ${agent.name}`}
      description={info.detail}
      width={520}
      footer={(
        <>
          <span className={styles.spacer} />
          <Link to={info.href}>
            <Button>{info.action}</Button>
          </Link>
        </>
      )}
    >
      <p className={styles.muted}>{info.detail}</p>
    </Drawer>
  );
}

export function AgentManageDrawers({
  agent, panel, onClose, onNotice, onError,
}: {
  agent: AgentRow | null;
  panel: AgentManagePanel | null;
  onClose: () => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  if (!agent || !panel) return null;
  const common = { agent, onClose, onNotice, onError };
  if (panel === "skills") return <SkillsPanel {...common} />;
  if (panel === "tools") return <ToolsPanel {...common} />;
  if (panel === "subagents") return <SubagentsPanel {...common} />;
  return <InfoPanel {...common} panel={panel} />;
}
