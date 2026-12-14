/** Expert config copy / reset / effective preview. */

import { useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Button, Dialog, Drawer, Empty, Tabs,
} from "@/components/ui";
import type { AgentRow } from "@/lib/api/wire";
import { agents as agentsApi } from "@/lib/api/endpoints";
import { useAgentSkills } from "@/features/skills/api";
import { useSubagents } from "@/features/subagents/api";
import { useAgentTools } from "@/features/tools/api";
import { usePlugins } from "@/features/plugins/api";
import { useAgentChannels } from "@/features/channels/api";
import { useMemorySettings } from "@/features/memory/api";
import { useCan } from "@/lib/auth/permissions";
import styles from "./AgentConfigDrawer.module.css";

type Section = "copy" | "reset" | "effective";

const MODULES: Array<[string, string, string]> = [
  ["skills", "技能", "复制专家装配的技能列表"],
  ["subagents", "子智能体", "复制子智能体定义，同名或同目录条目跳过"],
  ["tools", "工具", "复制所有工具的启用状态"],
  ["plugins", "插件工具", "只复制插件注册工具的启用状态"],
  ["mbti", "MBTI", "复制人格偏好"],
  ["channels", "通道", "通道会从源专家转移到目标专家"],
  ["memory", "记忆设置", "复制提取时机/模型，不复制记忆内容"],
];

const DEFAULT_MODULES = [
  "skills", "subagents", "tools", "plugins", "mbti", "memory",
];

const MODULE_LABELS: Record<string, string> = Object.fromEntries(
  MODULES.map(([key, label]) => [key, label]),
);

export function AgentConfigDrawer({
  open, agent, agents, onClose,
}: {
  open: boolean;
  agent: AgentRow | null;
  agents: AgentRow[];
  onClose: () => void;
}) {
  const client = useQueryClient();
  const canChannels = useCan("channel:read");
  const availableModules = useMemo(
    () => MODULES.filter(([key]) => key !== "channels" || canChannels),
    [canChannels],
  );
  const [section, setSection] = useState<Section>("copy");
  const [sourceId, setSourceId] = useState("");
  const [modules, setModules] = useState<string[]>(DEFAULT_MODULES);
  const [resetTarget, setResetTarget] = useState<string | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const others = useMemo(
    () => agents.filter((item) => item.agentId !== agent?.agentId),
    [agents, agent?.agentId],
  );

  useEffect(() => {
    if (!open) return;
    setSection("copy");
    setResult(null);
    setError(null);
    setModules(DEFAULT_MODULES);
    setSourceId("");
  }, [open]);

  const effectiveSourceId = others.some((item) => item.agentId === sourceId)
    ? sourceId
    : (others[0]?.agentId ?? "");
  const sourceIdOrNull = open ? (effectiveSourceId || null) : null;
  const targetId = open ? (agent?.agentId ?? null) : null;

  const sourceSkills = useAgentSkills(sourceIdOrNull);
  const sourceSubagents = useSubagents(sourceIdOrNull);
  const sourceTools = useAgentTools(sourceIdOrNull);
  const sourceChannels = useAgentChannels(sourceIdOrNull, canChannels);
  const sourceMemory = useMemorySettings(open ? effectiveSourceId || undefined : undefined);

  const targetSkills = useAgentSkills(targetId);
  const targetSubagents = useSubagents(targetId);
  const targetTools = useAgentTools(targetId);
  const targetChannels = useAgentChannels(targetId, canChannels);
  const targetMemory = useMemorySettings(open ? agent?.agentId : undefined);
  const pluginsQuery = usePlugins();

  const copy = useMutation({
    mutationFn: () => agentsApi.copyConfig(
      agent?.agentId ?? "", effectiveSourceId, modules,
    ),
    onSuccess: (data) => {
      const parts = Object.entries(data.copied)
        .filter(([, count]) => count > 0)
        .map(([key, count]) => `${MODULE_LABELS[key] ?? key} ${count} 项`);
      const warnings = data.warnings.length
        ? `。${data.warnings.join(" ")}` : "";
      setResult(
        `已复制${parts.length ? `：${parts.join("、")}` : "（没有新增项）"}${warnings}`,
      );
      setError(null);
      void client.invalidateQueries();
    },
    onError: (cause) => {
      setResult(null);
      setError(cause instanceof Error ? cause.message : "复制失败");
    },
  });

  const reset = useMutation({
    mutationFn: (module: string) => agentsApi.resetConfig(
      agent?.agentId ?? "", module,
    ),
    onSuccess: (data) => {
      setResetTarget(null);
      setResult(`已重置 ${MODULE_LABELS[data.module] ?? data.module}（清理 ${data.cleared} 项）`);
      setError(null);
      void client.invalidateQueries();
    },
    onError: (cause) => {
      setResetTarget(null);
      setError(cause instanceof Error ? cause.message : "重置失败");
    },
  });

  if (!agent) return null;

  const enabledTools = (targetTools.data?.items ?? [])
    .filter((item) => item.enabled).length;
  const totalTools = targetTools.data?.items.length ?? 0;
  const targetSkillNames = (targetSkills.data?.items ?? [])
    .map((item) => item.name);
  const targetSubagentNames = (targetSubagents.data?.items ?? [])
    .map((item) => item.name);
  const enabledChannels = (targetChannels.data?.items ?? [])
    .filter((item) => item.enabled);
  const plugins = pluginsQuery.data?.items ?? [];
  const pluginTools = new Set(plugins.flatMap((plugin) => plugin.tools));
  const pluginEnabled = plugins.filter((plugin) => (
    plugin.tools.length > 0
    && plugin.tools.every((key) => (
      targetTools.data?.items.find((item) => item.toolKey === key)?.enabled
    ))
  )).length;

  function toggleModule(key: string) {
    setModules((current) => (
      current.includes(key)
        ? current.filter((item) => item !== key)
        : [...current, key]
    ));
  }

  function countOf(module: string): number | null {
    if (module === "skills") return sourceSkills.data?.items.length ?? null;
    if (module === "subagents") return sourceSubagents.data?.items.length ?? null;
    if (module === "tools") return sourceTools.data?.items.length ?? null;
    if (module === "plugins") {
      return (sourceTools.data?.items ?? []).filter(
        (item) => pluginTools.has(item.toolKey) && item.enabled,
      ).length;
    }
    if (module === "mbti") return 1;
    if (module === "channels") {
      return (sourceChannels.data?.items ?? []).filter(
        (item) => item.enabled,
      ).length;
    }
    if (module === "memory") return sourceMemory.data ? 1 : null;
    return null;
  }

  const resetLabel = MODULES.find(([key]) => key === resetTarget)?.[1] ?? "";

  return (
    <Drawer
      open={open}
      onOpenChange={(next) => { if (!next) onClose(); }}
      title="配置操作"
      description={`当前专家：${agent.name}`}
      width={660}
      footer={(
        <>
          <span className={styles.footerHint}>
            复制和重置都会立即写入当前专家的配置。
          </span>
          <span className={styles.spacer} />
          <Button variant="secondary" onClick={onClose}>关闭</Button>
        </>
      )}
    >
      <div className={styles.body}>
        <Tabs
          ariaLabel="配置操作"
          value={section}
          onChange={(next) => { setSection(next as Section); setResult(null); setError(null); }}
          items={[
            { key: "copy", label: "复制配置" },
            { key: "reset", label: "重置模块" },
            { key: "effective", label: "生效预览" },
          ]}
        />

        {result ? <div className={styles.result}>{result}</div> : null}
        {error ? <div className={styles.error}>{error}</div> : null}

        {section === "copy" ? (
          <>
            {others.length === 0 ? (
              <Empty
                title="没有可复制的来源专家"
                hint="至少创建另一个专家后，才能复制配置。"
              />
            ) : (
              <>
                <label className={styles.field}>
                  <span>从哪个专家复制</span>
                  <select
                    className={styles.select}
                    data-testid="config-source"
                    value={effectiveSourceId}
                    onChange={(event) => setSourceId(event.target.value)}
                  >
                    {others.map((item) => (
                      <option key={item.agentId} value={item.agentId}>
                        {item.name}{item.status !== "published" ? " · 草稿" : ""}
                      </option>
                    ))}
                  </select>
                </label>

                <div className={styles.moduleGrid}>
                  {availableModules.map(([key, label, hint]) => {
                    const count = countOf(key);
                    return (
                      <label key={key} className={styles.moduleOption}>
                        <input
                          type="checkbox"
                          data-testid={`config-module-${key}`}
                          checked={modules.includes(key)}
                          onChange={() => toggleModule(key)}
                        />
                        <span>
                          <b>
                            {label}
                            {count !== null ? (
                              <em className={styles.count}>{count} 项</em>
                            ) : null}
                          </b>
                          <small>{hint}</small>
                        </span>
                      </label>
                    );
                  })}
                </div>

                {modules.includes("channels") ? (
                  <div className={styles.warning}>
                    通道只能属于一个专家。复制通道会把它们从「
                    {others.find((item) => item.agentId === effectiveSourceId)?.name}
                    」转移到「{agent.name}」，源专家会解绑。
                  </div>
                ) : null}

                <div className={styles.actions}>
                  <Button
                    data-testid="config-copy"
                    loading={copy.isPending}
                    disabled={!effectiveSourceId || modules.length === 0}
                    onClick={() => copy.mutate()}
                  >
                    复制到「{agent.name}」
                  </Button>
                </div>
              </>
            )}
          </>
        ) : null}

        {section === "reset" ? (
          <div className={styles.resetList}>
            {MODULES.map(([key, label, hint]) => (
              <div key={key} className={styles.resetRow}>
                <div>
                  <b>{label}</b>
                  <small>{hint}</small>
                </div>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid={`config-reset-${key}`}
                  onClick={() => setResetTarget(key)}
                >
                  重置
                </Button>
              </div>
            ))}
            <div className={styles.warning}>
              重置不可撤销。子智能体会恢复到只含内置「通用子智能体」；
              工具会恢复为跟随实例默认；通道会全部解绑。
            </div>
          </div>
        ) : null}

        {section === "effective" ? (
          <div className={styles.summary}>
            <section className={styles.summaryCard}>
              <h4>技能 <span>{targetSkillNames.length}</span></h4>
              <Chips values={targetSkillNames} />
            </section>
            <section className={styles.summaryCard}>
              <h4>子智能体 <span>{targetSubagentNames.length}</span></h4>
              <Chips values={targetSubagentNames} />
            </section>
            <section className={styles.summaryCard}>
              <h4>工具 <span>{enabledTools} / {totalTools}</span></h4>
              <p>已启用 {enabledTools} 个，跟随实例全局开关。</p>
            </section>
            <section className={styles.summaryCard}>
              <h4>插件 <span>{pluginEnabled} / {plugins.length}</span></h4>
              <p>实例已安装插件中，对本专家完全启用的数量。</p>
            </section>
            <section className={styles.summaryCard}>
              <h4>MBTI</h4>
              <p>{agent.mbti || "未设置"}</p>
            </section>
            <section className={styles.summaryCard}>
              <h4>通道 <span>{enabledChannels.length}</span></h4>
              <Chips values={enabledChannels.map((item) => item.displayName)} />
            </section>
            <section className={styles.summaryCard}>
              <h4>记忆设置</h4>
              <p>
                {targetMemory.data
                  ? `${targetMemory.data.enabled ? "已启用" : "已关闭"} · ${
                    targetMemory.data.captureMode === "turn_end" ? "回合结束"
                      : targetMemory.data.captureMode === "idle" ? "空闲后"
                        : "固定间隔"
                  } · ${targetMemory.data.extractorModel || "规则提取"}`
                  : "默认设置"}
              </p>
            </section>
          </div>
        ) : null}
      </div>

      <Dialog
        open={resetTarget !== null}
        onOpenChange={(next) => { if (!next) setResetTarget(null); }}
        title={`重置${resetLabel}？`}
        description={`这会清除「${agent.name}」的${resetLabel}配置。`}
        width={420}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setResetTarget(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              data-testid="config-reset-confirm"
              loading={reset.isPending}
              onClick={() => {
                if (resetTarget) reset.mutate(resetTarget);
              }}
            >
              确认重置
            </Button>
          </>
        )}
      >
        <p className={styles.resetNote}>
          重置后无法撤销；不会删除记忆内容或专家本身。
        </p>
      </Dialog>
    </Drawer>
  );
}

function Chips({ values }: { values: string[] }) {
  if (values.length === 0) return <p>无</p>;
  return (
    <div className={styles.chips}>
      {values.slice(0, 8).map((value) => (
        <span key={value} className={styles.chip}>{value}</span>
      ))}
      {values.length > 8 ? (
        <span className={styles.chip}>+{values.length - 8}</span>
      ) : null}
    </div>
  );
}
