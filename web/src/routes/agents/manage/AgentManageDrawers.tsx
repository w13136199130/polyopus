/** Octop-style module dialogs opened from the expert card ⋯ menu. */

import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import {
  Button, Empty, ErrorState, Loading, StatusTag, Switch, Tabs,
} from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import type {
  AgentRow, AgentToolBinding, PluginRow,
} from "@/lib/api/wire";
import {
  usePlugins, useTogglePlugin,
} from "@/features/plugins/api";
import {
  useAgentChannels, useSetAgentChannels,
} from "@/features/channels/api";
import { useAgentTools, useSetAgentTools, useTools } from "@/features/tools/api";
import {
  categoryRank, toolMeta, toolOrderRank,
} from "@/features/tools/meta";
import { SkillsPanel } from "@/routes/personalization/SkillsPanel";
import { SubagentsPanel } from "@/routes/personalization/SubagentsPanel";
import { MbtiPanel } from "@/routes/personalization/MbtiPanel";
import { MemoryPanel } from "@/routes/personalization/MemoryPanel";
import { AgentModuleDialog } from "./AgentModuleDialog";
import { useExpertT } from "@/lib/expertI18n";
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

function SkillsManagePanel({ agent, onClose }: PanelProps) {
  const ct = useExpertT();
  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("技能")}
    >
      <SkillsPanel expertId={agent.agentId} embedded />
    </AgentModuleDialog>
  );
}

function MbtiManagePanel({ agent, onClose }: PanelProps) {
  const ct = useExpertT();
  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("MBTI 风格偏好")}
    >
      <MbtiPanel agent={agent} />
    </AgentModuleDialog>
  );
}

function MemoryManagePanel({ agent, onClose }: PanelProps) {
  const ct = useExpertT();
  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("记忆")}
    >
      <MemoryPanel agentId={agent.agentId} />
    </AgentModuleDialog>
  );
}

function SubagentsManagePanel({ agent, onClose }: PanelProps) {
  const ct = useExpertT();
  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("子智能体管理")}
    >
      <SubagentsPanel agent={agent} />
    </AgentModuleDialog>
  );
}

type ToolTab = "builtin" | "plugin" | "collab";

function ToolsPanel({ agent, onClose, onNotice, onError }: PanelProps) {
  const ct = useExpertT();
  const canWrite = useCan("agent:write");
  const toolsQuery = useAgentTools(agent.agentId);
  const catalogQuery = useTools();
  const save = useSetAgentTools(agent.agentId);
  const [draft, setDraft] = useState<AgentToolBinding[]>([]);
  const [tab, setTab] = useState<ToolTab>("builtin");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (toolsQuery.data?.items) setDraft(toolsQuery.data.items);
  }, [toolsQuery.data]);

  const catalog = useMemo(
    () => catalogQuery.data?.items ?? [],
    [catalogQuery.data],
  );
  const metaOf = useMemo(
    () => new Map(catalog.map((item) => [item.toolKey, item])),
    [catalog],
  );
  const rows = draft.map((binding) => {
    const meta = metaOf.get(binding.toolKey);
    return {
      ...binding,
      source: meta?.source ?? "builtin",
      description: meta?.description ?? "",
      ...toolMeta(binding.toolKey, meta?.source ?? "builtin"),
    };
  }).sort((left, right) => (
    toolOrderRank(left.toolKey) - toolOrderRank(right.toolKey)
    || left.toolKey.localeCompare(right.toolKey)
  ));
  const builtin = rows.filter((row) => row.source === "builtin");
  const plugin = rows.filter((row) => row.source !== "builtin");
  const collab = rows.filter((row) => row.toolKey === "subagent");
  const active = tab === "builtin" ? builtin : tab === "plugin" ? plugin : collab;
  const groups = new Map<string, typeof active>();
  for (const row of active) {
    groups.set(row.category, [...(groups.get(row.category) ?? []), row]);
  }
  const groupEntries = [...groups.entries()].sort(
    ([left], [right]) => categoryRank(left) - categoryRank(right),
  );

  const busy = saving || save.isPending;

  async function persistTools(next: AgentToolBinding[], message: string) {
    const previous = draft;
    setDraft(next);
    setSaving(true);
    try {
      await save.mutateAsync(
        next.map((item) => ({ toolKey: item.toolKey, enabled: item.enabled })),
      );
      onNotice(message);
    } catch (err) {
      setDraft(previous);
      onError(err instanceof Error ? err.message : ct("保存失败"));
    } finally {
      setSaving(false);
    }
  }

  function toggleTool(item: { toolKey: string; label: string }, next: boolean) {
    const rows = draft.map((row) => (
      row.toolKey === item.toolKey ? { ...row, enabled: next } : row
    ));
    void persistTools(
      rows,
      next
        ? ct("已启用 {name}", { name: ct(item.label) })
        : ct("已停用 {name}", { name: ct(item.label) }),
    );
  }

  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("工具")}
      footer={(
        <>
          <span className={styles.muted}>{ct("开关切换后立即保存")}</span>
          <span className={styles.spacer} />
          <Button variant="secondary" onClick={onClose}>{ct("关闭")}</Button>
        </>
      )}
    >
      <Tabs
        ariaLabel={ct("工具分区")}
        size="lg"
        value={tab}
        onChange={(next) => setTab(next as ToolTab)}
        items={[
          {
            key: "builtin", label: ct("内置工具"), badge: builtin.length,
            testId: "agent-tools-tab-builtin",
          },
          {
            key: "plugin", label: ct("插件工具"), badge: plugin.length,
            testId: "agent-tools-tab-plugin",
          },
          {
            key: "collab", label: ct("智能体协作"), badge: collab.length,
            testId: "agent-tools-tab-collab",
          },
        ]}
      />
      <p className={styles.moduleNote}>
        {ct("关闭后模型将无法调用该工具；系统必需工具不可关闭。插件工具安装后会出现在这里。")}
      </p>
      {toolsQuery.isLoading || catalogQuery.isLoading ? (
        <Loading label={ct("载入工具…")} />
      ) : toolsQuery.isError ? (
        <ErrorState
          message={ct("工具加载失败")}
          onRetry={() => void toolsQuery.refetch()}
        />
      ) : active.length === 0 ? (
        <Empty
          title={
            tab === "plugin" ? ct("暂无插件工具")
              : tab === "collab" ? ct("暂无协作工具") : ct("暂无可配置工具")
          }
          hint={tab === "plugin" ? ct("在插件管理中安装带工具的插件。") : undefined}
        />
      ) : (
        groupEntries.map(([category, items]) => (
          <section key={category} className={styles.moduleSection}>
            <h3>{ct(category)}</h3>
            <div className={`${styles.moduleGrid} ${styles.moduleGridCompact}`}>
              {items.map((item) => (
                <article key={item.toolKey} className={styles.moduleCard}>
                  <div className={styles.moduleCardHead}>
                    <span className={styles.moduleIcon}>{item.icon}</span>
                    <span className={styles.moduleIdentity}>
                      <b>{ct(item.label)}</b>
                      <small>{item.toolKey}</small>
                    </span>
                    <Switch
                      testId="agent-tool-toggle"
                      label={ct("启用 {name}", { name: ct(item.label) })}
                      checked={item.enabled}
                      disabled={!canWrite || busy}
                      onChange={(next) => toggleTool(item, next)}
                    />
                  </div>
                  <p className={styles.moduleCardDesc}>
                    {item.description || ct("暂无说明")}
                  </p>
                </article>
              ))}
            </div>
          </section>
        ))
      )}
    </AgentModuleDialog>
  );
}

function PluginsPanel({ onClose, onNotice, onError }: PanelProps) {
  const ct = useExpertT();
  const canWrite = useCan("admin:write");
  const pluginsQuery = usePlugins();
  const togglePlugin = useTogglePlugin();
  const items = pluginsQuery.data?.items ?? [];

  function toggle(plugin: PluginRow, next: boolean) {
    togglePlugin.mutate(
      { pluginId: plugin.pluginId, enabled: next },
      {
        onSuccess: () => onNotice(
          next
            ? ct("已启用插件「{name}」", { name: plugin.name })
            : ct("已停用插件「{name}」", { name: plugin.name }),
        ),
        onError: (err) => onError(
          err instanceof Error ? err.message : ct("插件状态更新失败"),
        ),
      },
    );
  }

  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("插件")}
      footer={(
        <>
          <span className={styles.muted}>{ct("插件由实例统一安装和授权")}</span>
          <span className={styles.spacer} />
          {canWrite ? (
            <Link to="/admin?tab=plugins" onClick={onClose}>
              <Button variant="outline">{ct("打开插件管理")}</Button>
            </Link>
          ) : null}
        </>
      )}
    >
      <p className={styles.moduleNote}>
        {ct("插件由实例统一安装；这里控制实例级启停，启用后可在个性化或工具抽屉中按专家装配工具。")}
      </p>
      <div className={styles.moduleToolbar}>
        <span className={styles.muted}>{ct("已安装 {n} 个插件", { n: items.length })}</span>
        <span className={styles.spacer} />
        <Button
          size="sm"
          variant="ghost"
          loading={pluginsQuery.isFetching}
          onClick={() => void pluginsQuery.refetch()}
        >
          {ct("刷新")}
        </Button>
      </div>
      {pluginsQuery.isLoading ? (
        <Loading label={ct("载入插件…")} />
      ) : pluginsQuery.isError ? (
        <ErrorState
          message={ct("插件加载失败")}
          onRetry={() => void pluginsQuery.refetch()}
        />
      ) : items.length === 0 ? (
        <Empty
          title={ct("还没有安装插件")}
          hint={ct("到插件管理从插件市场安装真实可执行插件。")}
        />
      ) : (
        <div className={styles.moduleGrid}>
          {items.map((plugin: PluginRow) => {
            const enabled = plugin.status === "ready" || plugin.status === "enabled";
            return (
              <article key={plugin.pluginId} className={styles.moduleCard}>
                <div className={styles.moduleCardHead}>
                  <span className={styles.moduleIcon}>🧩</span>
                  <span className={styles.moduleIdentity}>
                    <b>{plugin.name}</b>
                    <small>{plugin.pluginId} · v{plugin.version}</small>
                  </span>
                  <Switch
                    testId="agent-plugin-toggle"
                    label={enabled
                      ? ct("停用 {name}", { name: plugin.name })
                      : ct("启用 {name}", { name: plugin.name })}
                    checked={enabled}
                    disabled={!canWrite || plugin.status === "failed"}
                    onChange={(next) => toggle(plugin, next)}
                  />
                </div>
                <p className={styles.moduleCardDesc}>
                  {plugin.tools.length
                    ? ct("工具：{list}", { list: plugin.tools.slice(0, 4).join("、") })
                    : ct("未注册工具")}
                </p>
                <div className={styles.moduleCardFoot}>
                  <StatusTag tone={
                    enabled ? "green"
                      : plugin.status === "failed" ? "red" : "neutral"
                  }>
                    {enabled ? ct("已启用")
                      : plugin.status === "failed" ? ct("异常") : ct("已停用")}
                  </StatusTag>
                  <span className={styles.muted}>
                    {plugin.signed ? ct("已签名") : ct("未签名")} · {ct("{n} 项权限", { n: plugin.permissions.length })}
                  </span>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </AgentModuleDialog>
  );
}

const MORE_CHANNELS: Array<[string, string, string]> = [
  ["微信", "私聊 / 群聊助手", "随 v1.1 接入"],
  ["QQ", "QQ 机器人", "随 v1.1 接入"],
  ["企业微信", "群机器人 / 应用消息", "随 v1.1 接入"],
  ["钉钉", "群机器人与审批", "随 v1.1 接入"],
  ["元宝", "腾讯元宝通道", "随 v1.1 接入"],
  ["小艺", "华为小艺通道", "随 v1.1 接入"],
  ["MQTT", "IoT / 机器人消息", "随 v1.1 接入"],
];

function ChannelsPanel({ agent, onClose, onNotice, onError }: PanelProps) {
  const ct = useExpertT();
  const channelsQuery = useAgentChannels(agent.agentId);
  const save = useSetAgentChannels(agent.agentId);
  const items = channelsQuery.data?.items ?? [];
  const enabledIds = items.filter((row) => row.enabled).map((row) => row.channelId);

  function toggle(row: { channelId: string; displayName: string }, next: boolean) {
    const ids = next
      ? [...enabledIds, row.channelId]
      : enabledIds.filter((id) => id !== row.channelId);
    save.mutate(ids, {
      onSuccess: () => onNotice(
        next
          ? ct("已绑定通道「{name}」", { name: row.displayName })
          : ct("已解绑通道「{name}」", { name: row.displayName }),
      ),
      onError: (err) => onError(
        err instanceof Error ? err.message : ct("通道绑定失败"),
      ),
    });
  }

  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("通道")}
      footer={(
        <>
          <span className={styles.muted}>{ct("一个通道只路由到一个专家")}</span>
          <span className={styles.spacer} />
          <Link to="/channels" onClick={onClose}>
            <Button variant="outline">{ct("打开通道管理")}</Button>
          </Link>
        </>
      )}
    >
      <div className={styles.moduleToolbar}>
        <span className={styles.muted}>
          {ct("当前支持 4 个通道，{name} 已绑定 {n} 个", { name: agent.name, n: enabledIds.length })}
        </span>
        <span className={styles.spacer} />
        <Button
          size="sm"
          variant="ghost"
          loading={channelsQuery.isFetching}
          onClick={() => void channelsQuery.refetch()}
        >
          {ct("刷新")}
        </Button>
      </div>
      <p className={styles.moduleNote}>
        {ct("打开表示该通道的消息由「{name}」接收；通道本身仍是实例级配置。", { name: agent.name })}
      </p>
      {channelsQuery.isLoading ? (
        <Loading label={ct("载入通道…")} />
      ) : channelsQuery.isError ? (
        <ErrorState
          message={ct("通道加载失败")}
          onRetry={() => void channelsQuery.refetch()}
        />
      ) : (
        <div className={`${styles.moduleGrid} ${styles.moduleGridCompact}`}>
          {items.map((row) => (
            <article key={row.channelId} className={styles.moduleCard}>
              <div className={styles.moduleCardHead}>
                <span className={styles.moduleIcon}>{ct("飞")}</span>
                <span className={styles.moduleIdentity}>
                  <b>{row.displayName}</b>
                  <small>{row.appId ?? row.kind}</small>
                </span>
                <Switch
                  testId="agent-channel-toggle"
                  label={row.enabled
                    ? ct("解绑 {name}", { name: row.displayName })
                    : ct("绑定 {name}", { name: row.displayName })}
                  checked={row.enabled}
                  disabled={save.isPending}
                  onChange={(next) => toggle(row, next)}
                />
              </div>
              <p className={styles.moduleCardDesc}>
                {ct("群消息自动建单，审批结果回传飞书。")}
              </p>
              <div className={styles.moduleCardFoot}>
                <StatusTag tone={row.status === "active" ? "green" : "neutral"}>
                  {row.status === "active" ? ct("已启用") : ct("已停用")}
                </StatusTag>
                {!row.enabled && row.boundAgentName ? (
                  <span className={styles.muted}>
                    {ct("当前绑定：{name}", { name: row.boundAgentName })}
                  </span>
                ) : null}
                {row.lastError ? (
                  <span className={styles.muted}>{row.lastError}</span>
                ) : null}
              </div>
            </article>
          ))}
          {MORE_CHANNELS.map(([name, detail, tag]) => (
            <article
              key={name}
              className={`${styles.moduleCard} ${styles.moduleCardOff}`}
            >
              <div className={styles.moduleCardHead}>
                <span className={styles.moduleIcon}>{name.slice(0, 1)}</span>
                <span className={styles.moduleIdentity}>
                  <b>{ct(name)}</b>
                  <small>{ct(detail)}</small>
                </span>
                <StatusTag tone="neutral">{ct(tag)}</StatusTag>
              </div>
              <p className={styles.moduleCardDesc}>{ct("当前版本只接入飞书。")}</p>
            </article>
          ))}
        </div>
      )}
    </AgentModuleDialog>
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
  if (panel === "skills") return <SkillsManagePanel {...common} />;
  if (panel === "subagents") return <SubagentsManagePanel {...common} />;
  if (panel === "tools") return <ToolsPanel {...common} />;
  if (panel === "plugins") return <PluginsPanel {...common} />;
  if (panel === "mbti") return <MbtiManagePanel {...common} />;
  if (panel === "memory") return <MemoryManagePanel {...common} />;
  return <ChannelsPanel {...common} />;
}
