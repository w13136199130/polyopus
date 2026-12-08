/** 个性化右侧模块：全部按当前专家读取/保存配置。 */

import { useEffect, useState } from "react";
import { Link } from "react-router";
import {
  Button, Empty, ErrorState, Loading, StatusTag, Switch,
} from "@/components/ui";
import {
  useAgentChannels, useSetAgentChannels,
} from "@/features/channels/api";
import { usePlugins } from "@/features/plugins/api";
import {
  useAgentTools, useSetAgentTools, useTools,
} from "@/features/tools/api";
import type {
  AgentRow, AgentToolBinding,
} from "@/lib/api/wire";
import styles from "./PersonalizationPage.module.css";

interface PanelProps {
  agent: AgentRow | null;
}

const TOOL_LABELS: Record<string, string> = {
  "fs.list": "列出目录",
  "fs.read": "读取文件",
  "fs.write": "写入文件",
  "fs.edit": "编辑文件",
  "fs.glob": "查找文件",
  "fs.grep": "搜索内容",
  "time.now": "当前时间",
  "demo.sleep": "演示等待",
};

function NoExpert() {
  return (
    <Empty
      title="先选择一个专家"
      hint="在页面顶部的专家选择器中选择要配置的专家。"
    />
  );
}

function PanelState({
  loading,
  error,
  onRetry,
}: {
  loading: boolean;
  error: boolean;
  onRetry: () => void;
}) {
  if (loading) return <Loading label="载入…" />;
  if (error) return <ErrorState message="加载失败" onRetry={onRetry} />;
  return null;
}

export function ToolsPanel({ agent }: PanelProps) {
  const query = useAgentTools(agent?.agentId ?? null);
  const catalogQuery = useTools();
  const save = useSetAgentTools(agent?.agentId ?? "");
  const [draft, setDraft] = useState<AgentToolBinding[]>([]);

  useEffect(() => {
    if (query.data?.items) setDraft(query.data.items);
  }, [query.data]);

  if (!agent) return <NoExpert />;

  const catalog = new Map(
    (catalogQuery.data?.items ?? []).map((item) => [item.toolKey, item]),
  );
  const rows = [...draft].sort((left, right) => (
    left.toolKey.localeCompare(right.toolKey)
  ));

  async function saveTools() {
    if (!agent) return;
    await save.mutateAsync(
      draft.map((item) => ({ toolKey: item.toolKey, enabled: item.enabled })),
    );
  }

  return (
    <div className={styles.panel}>
      <div className={styles.panelNote}>
        这些开关只影响「{agent.name}」；全局注册状态由实例管理员维护。
      </div>
      <PanelState
        loading={query.isLoading || catalogQuery.isLoading}
        error={query.isError}
        onRetry={() => void query.refetch()}
      />
      {!query.isLoading && !query.isError ? (
        <>
          {rows.length === 0 ? <Empty title="没有可配置的工具" /> : (
            <div className={styles.cards}>
              {rows.map((tool) => {
                const meta = catalog.get(tool.toolKey);
                return (
                  <article key={tool.toolKey} className={styles.miniCard}>
                    <div className={styles.miniHead}>
                      <b>{TOOL_LABELS[tool.toolKey] ?? tool.toolKey}</b>
                      <span className={styles.miniMeta}>{tool.toolKey}</span>
                      <span className={styles.spacer} />
                      <Switch
                        testId="personalization-agent-tool"
                        label={`启用 ${tool.toolKey}`}
                        checked={tool.enabled}
                        onChange={(next) => setDraft((current) => current.map(
                          (row) => row.toolKey === tool.toolKey
                            ? { ...row, enabled: next } : row,
                        ))}
                      />
                    </div>
                    <p className={styles.miniDesc}>
                      {meta?.description || "暂无说明"}
                    </p>
                  </article>
                );
              })}
            </div>
          )}
          <div className={styles.rowActions}>
            <Button
              data-testid="personalization-tools-save"
              loading={save.isPending}
              onClick={() => void saveTools()}
            >
              保存工具设置
            </Button>
          </div>
        </>
      ) : null}
    </div>
  );
}

export function PluginsPanel({ agent }: PanelProps) {
  const pluginsQuery = usePlugins();
  const toolsQuery = useAgentTools(agent?.agentId ?? null);
  const save = useSetAgentTools(agent?.agentId ?? "");
  const [draft, setDraft] = useState<AgentToolBinding[]>([]);

  useEffect(() => {
    if (toolsQuery.data?.items) setDraft(toolsQuery.data.items);
  }, [toolsQuery.data]);

  if (!agent) return <NoExpert />;

  const plugins = pluginsQuery.data?.items ?? [];

  function pluginEnabled(plugin: { tools: string[] }): boolean {
    if (plugin.tools.length === 0) return false;
    return plugin.tools.every((key) => (
      draft.find((row) => row.toolKey === key)?.enabled === true
    ));
  }

  function togglePluginTools(pluginId: string, next: boolean) {
    const plugin = plugins.find((item) => item.pluginId === pluginId);
    if (!plugin) return;
    setDraft((current) => current.map((row) => (
      plugin.tools.includes(row.toolKey)
        ? { ...row, enabled: next }
        : row
    )));
  }

  async function savePlugins() {
    if (!agent) return;
    await save.mutateAsync(
      draft.map((item) => ({ toolKey: item.toolKey, enabled: item.enabled })),
    );
  }

  return (
    <div className={styles.panel}>
      <div className={styles.panelNote}>
        插件本身由实例安装；这里控制「{agent.name}」能否调用插件注册的工具。
      </div>
      <PanelState
        loading={pluginsQuery.isLoading || toolsQuery.isLoading}
        error={pluginsQuery.isError}
        onRetry={() => void pluginsQuery.refetch()}
      />
      {!pluginsQuery.isLoading && !pluginsQuery.isError ? (
        <>
          {plugins.length === 0 ? <Empty title="还没有安装插件" /> : (
            <div className={styles.cards}>
              {plugins.map((plugin) => {
                const enabled = pluginEnabled(plugin);
                return (
                  <article key={plugin.pluginId} className={styles.miniCard}>
                    <div className={styles.miniHead}>
                      <b>{plugin.name}</b>
                      <StatusTag tone={plugin.status === "enabled" ? "green" : "neutral"}>
                        {plugin.status === "enabled" ? "实例启用" : "实例停用"}
                      </StatusTag>
                      <span className={styles.spacer} />
                      <Switch
                        testId="personalization-plugin-toggle"
                        label={`${enabled ? "停用" : "启用"} ${plugin.name} 的插件工具`}
                        checked={enabled}
                        disabled={plugin.status !== "enabled" || plugin.tools.length === 0}
                        onChange={(next) => togglePluginTools(plugin.pluginId, next)}
                      />
                    </div>
                    <p className={styles.miniDesc}>
                      {plugin.tools.length
                        ? `工具：${plugin.tools.join("、")}`
                        : "未注册工具"}
                    </p>
                  </article>
                );
              })}
            </div>
          )}
          <div className={styles.rowActions}>
            <Button
              data-testid="personalization-plugins-save"
              loading={save.isPending}
              onClick={() => void savePlugins()}
            >
              保存插件工具
            </Button>
          </div>
        </>
      ) : null}
    </div>
  );
}

export function ChannelsPanel({ agent }: PanelProps) {
  const query = useAgentChannels(agent?.agentId ?? null);
  const save = useSetAgentChannels(agent?.agentId ?? "");

  if (!agent) return <NoExpert />;

  const items = query.data?.items ?? [];
  const enabledIds = items.filter((item) => item.enabled).map((item) => item.channelId);

  function toggle(channelId: string, next: boolean) {
    const ids = next
      ? [...enabledIds, channelId]
      : enabledIds.filter((id) => id !== channelId);
    save.mutate(ids);
  }

  return (
    <div className={styles.panel}>
      <div className={styles.panelNote}>
        一个通道只能路由到一个专家；打开表示「{agent.name}」接收该通道消息。
        <Link to="/channels"> 打开通道管理</Link>
      </div>
      <PanelState
        loading={query.isLoading}
        error={query.isError}
        onRetry={() => void query.refetch()}
      />
      {!query.isLoading && !query.isError ? (
        items.length === 0 ? <Empty title="还没有配置通道" /> : (
          <div className={styles.cards}>
            {items.map((channel) => (
              <article key={channel.channelId} className={styles.miniCard}>
                <div className={styles.miniHead}>
                  <b>{channel.displayName}</b>
                  <StatusTag tone={channel.status === "active" ? "green" : "neutral"}>
                    {channel.status === "active" ? "已启用" : "已停用"}
                  </StatusTag>
                  <span className={styles.spacer} />
                  <Switch
                    testId="personalization-channel-toggle"
                    label={`${channel.enabled ? "解绑" : "绑定"} ${channel.displayName}`}
                    checked={channel.enabled}
                    disabled={save.isPending}
                    onChange={(next) => toggle(channel.channelId, next)}
                  />
                </div>
                <span className={styles.miniMeta}>
                  {channel.kind} · {channel.channelId}
                </span>
                {!channel.enabled && channel.boundAgentName ? (
                  <p className={styles.miniDesc}>
                    当前绑定：{channel.boundAgentName}
                  </p>
                ) : null}
              </article>
            ))}
          </div>
        )
      ) : null}
    </div>
  );
}
