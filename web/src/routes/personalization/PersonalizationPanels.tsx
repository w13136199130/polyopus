/** 个性化右侧模块：全部按当前专家读取/保存配置。 */

import { useEffect, useState } from "react";
import { Link } from "react-router";
import {
  Button, Chip, Dialog, Empty, ErrorState, Loading, StatusTag, Switch, Toast,
  type ToastTone,
} from "@/components/ui";
import {
  useAgentChannels, useSetAgentChannels,
} from "@/features/channels/api";
import { useKnowledgeBases } from "@/features/knowledge/api";
import { useUpdateAgent } from "@/features/agents/api";
import {
  usePlugins, useTogglePlugin,
} from "@/features/plugins/api";
import { useCan } from "@/lib/auth/permissions";
import {
  personalizationShellText, usePersonalizationShellT,
} from "@/lib/personalizationShellI18n";
import { categoryRank, toolMeta as metaOfTool } from "@/features/tools/meta";
import {
  useAgentTools, useSetAgentTools, useTools,
} from "@/features/tools/api";
import type {
  AgentRow, AgentToolBinding,
} from "@/lib/api/wire";
import styles from "./PersonalizationPage.module.css";
import toolStyles from "./ToolsPluginsPanel.module.css";

interface PanelProps {
  agent: AgentRow | null;
}

function NoExpert() {
  const ct = usePersonalizationShellT();
  return (
    <Empty
      title={ct("先选择一个专家")}
      hint={ct("在页面顶部的专家选择器中选择要配置的专家。")}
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
  const ct = usePersonalizationShellT();
  if (loading) return <Loading label={ct("载入…")} />;
  if (error) return <ErrorState message={ct("加载失败")} onRetry={onRetry} />;
  return null;
}

const RISK_LABELS: Record<string, string> = {
  low: "低风险",
  medium: "中风险",
  high: "高风险",
  critical: "严重",
};

const SOURCE_LABELS: Record<string, string> = {
  builtin: "内置",
  plugin: "插件",
  mcp: "MCP",
};

function sourceLabel(source: string): string {
  return personalizationShellText(SOURCE_LABELS[source] ?? source);
}

export function ToolsPanel({ agent }: PanelProps) {
  const ct = usePersonalizationShellT();
  const query = useAgentTools(agent?.agentId ?? null);
  const catalogQuery = useTools();
  const pluginsQuery = usePlugins();
  const save = useSetAgentTools(agent?.agentId ?? "");
  const [draft, setDraft] = useState<AgentToolBinding[]>([]);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<{
    message: string;
    tone: ToastTone;
  } | null>(null);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<"all" | "enabled" | "disabled">("all");
  const [viewing, setViewing] = useState<{
    toolKey: string;
    label: string;
    description: string;
    risk: string;
    source: string;
    scopes: string[];
    schema: Record<string, unknown>;
  } | null>(null);

  useEffect(() => {
    if (query.data?.items) setDraft(query.data.items);
  }, [query.data]);

  if (!agent) return <NoExpert />;

  const catalog = new Map(
    (catalogQuery.data?.items ?? []).map((item) => [item.toolKey, item]),
  );
  const runtimePlugins = (pluginsQuery.data?.items ?? [])
    .filter((plugin) => plugin.runtimeReady);
  const pluginRuntimeReady = runtimePlugins.length > 0;
  const isRuntimePluginTool = (toolKey: string) => runtimePlugins.some(
    (plugin) => toolKey.startsWith(`plugin.${plugin.pluginId}.`),
  );
  const rows = draft.map((binding) => {
    const meta = catalog.get(binding.toolKey);
    const display = metaOfTool(binding.toolKey, meta?.source ?? "builtin");
    return {
      ...binding,
      ...display,
      description: meta?.description ?? "",
      risk: meta?.risk ?? "low",
      source: meta?.source ?? "builtin",
      scopes: meta?.scopes ?? [],
      schema: meta?.inputSchema ?? {},
      enabledGlobal: meta?.enabledGlobal ?? true,
      sideEffects: meta?.sideEffects ?? false,
      idempotent: meta?.idempotent ?? true,
    };
  }).filter((row) => row.source !== "plugin" || isRuntimePluginTool(row.toolKey))
    .sort((left, right) => (
      categoryRank(left.category) - categoryRank(right.category)
      || left.label.localeCompare(right.label)
      || left.toolKey.localeCompare(right.toolKey)
    ));
  const needle = search.trim().toLowerCase();
  const visible = rows.filter((row) => {
    if (filter === "enabled" && !row.enabled) return false;
    if (filter === "disabled" && row.enabled) return false;
    if (!needle) return true;
    return `${ct(row.label)} ${row.toolKey} ${row.description} ${ct(row.category)} ${row.label} ${row.category}`
      .toLowerCase().includes(needle);
  });
  const groups = new Map<string, typeof visible>();
  for (const row of visible) {
    groups.set(row.category, [...(groups.get(row.category) ?? []), row]);
  }
  const groupEntries = [...groups.entries()].sort(
    ([left], [right]) => categoryRank(left) - categoryRank(right),
  );
  const enabledCount = rows.filter((row) => row.enabled).length;
  const editable = rows.filter((row) => row.enabledGlobal);

  const busy = saving || save.isPending;

  async function persistTools(next: AgentToolBinding[], message: string) {
    const previous = draft;
    setDraft(next);
    setSaving(true);
    try {
      await save.mutateAsync(
        next.map((item) => ({ toolKey: item.toolKey, enabled: item.enabled })),
      );
      setNotice({ message, tone: "success" });
    } catch (cause) {
      setDraft(previous);
      setNotice({
        message: cause instanceof Error
          ? ct("保存失败：{error}", { error: cause.message })
          : ct("保存失败"),
        tone: "error",
      });
    } finally {
      setSaving(false);
    }
  }

  function toggleTool(toolKey: string, label: string, enabled: boolean) {
    const next = draft.map((row) => (
      row.toolKey === toolKey ? { ...row, enabled } : row
    ));
    const name = ct(label);
    void persistTools(
      next,
      enabled
        ? ct("{label}已启用", { label: name })
        : ct("{label}已停用", { label: name }),
    );
  }

  function setAll(enabled: boolean) {
    const keys = new Set(editable.map((row) => row.toolKey));
    const next = draft.map((row) => (
      keys.has(row.toolKey) ? { ...row, enabled } : row
    ));
    void persistTools(next, ct(enabled ? "已全部启用" : "已全部停用"));
  }

  return (
    <div className={toolStyles.panel}>
      <div className={toolStyles.toolbar}>
        <input
          className={toolStyles.search}
          type="search"
          aria-label={ct("搜索工具")}
          placeholder={ct("搜索工具名称、key 或说明")}
          data-testid="tools-search"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <div className={toolStyles.chips}>
          {(["all", "enabled", "disabled"] as const).map((key) => (
            <Chip key={key} active={filter === key} onClick={() => setFilter(key)}>
              {ct(key === "all" ? "全部" : key === "enabled" ? "已启用" : "未启用")}
            </Chip>
          ))}
        </div>
        <span className={toolStyles.spacer} />
        <span className={toolStyles.meta}>
          {ct("已启用 {count} / {total}", { count: enabledCount, total: rows.length })}
        </span>
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => setAll(true)}
        >
          {ct("全部启用")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => setAll(false)}
        >
          {ct("全部停用")}
        </Button>
      </div>

      <div className={toolStyles.meta}>
        {ct("这些开关只影响「{name}」，切换后立即保存；实例管理员未启用的工具不可编辑。", {
          name: agent.name,
        })}
      </div>
      {!pluginRuntimeReady ? (
        <div className={toolStyles.meta} data-testid="tools-plugin-notice">
          {ct("插件工具运行时未开放，已从可配置列表隐藏。")}
        </div>
      ) : null}
      <PanelState
        loading={query.isLoading || catalogQuery.isLoading}
        error={query.isError}
        onRetry={() => void query.refetch()}
      />
      {!query.isLoading && !query.isError ? (
        <>
          {visible.length === 0 ? (
            <Empty
              title={ct("没有匹配的工具")}
              hint={ct("换个关键词、状态或分类试试。")}
            />
          ) : (
            <div className={toolStyles.panel}>
              {groupEntries.map(([category, items]) => (
                <section key={category} className={toolStyles.group}>
                  <div className={toolStyles.groupHead}>
                    <b>{ct(category)}</b>
                    <span className={toolStyles.groupCount}>{items.length}</span>
                  </div>
                  <div className={toolStyles.grid}>
                    {items.map((tool) => (
                      <article
                        key={tool.toolKey}
                        className={toolStyles.card}
                        data-testid="personalization-tool-card"
                      >
                        <div className={toolStyles.cardHead}>
                          <span className={toolStyles.icon}>{tool.icon}</span>
                          <span className={toolStyles.identity}>
                            <b>{ct(tool.label)}</b>
                            <code>{tool.toolKey}</code>
                          </span>
                          <span className={toolStyles.spacer} />
                          <Switch
                            testId="personalization-agent-tool"
                            label={ct("启用 {name}", { name: tool.toolKey })}
                            checked={tool.enabled}
                            disabled={!tool.enabledGlobal || busy}
                            onChange={(next) => toggleTool(
                              tool.toolKey, tool.label, next,
                            )}
                          />
                        </div>
                        <p className={toolStyles.cardDesc}>
                          {tool.description || ct("暂无说明")}
                        </p>
                        <div className={toolStyles.tags}>
                          <span className={`${toolStyles.tag} ${
                            tool.risk === "low" ? toolStyles.riskLow
                              : tool.risk === "medium" ? toolStyles.riskMedium
                                : toolStyles.riskHigh
                          }`}>
                            {ct(RISK_LABELS[tool.risk] ?? tool.risk)}
                          </span>
                          {tool.sideEffects ? (
                            <span className={toolStyles.tag}>{ct("有副作用")}</span>
                          ) : null}
                          {!tool.enabledGlobal ? (
                            <span className={`${toolStyles.tag} ${toolStyles.blocked}`}>
                              {ct("实例未启用")}
                            </span>
                          ) : null}
                        </div>
                        <div className={toolStyles.cardFoot}>
                          <code>{sourceLabel(tool.source)}</code>
                          <span className={toolStyles.spacer} />
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => setViewing({
                              toolKey: tool.toolKey,
                              label: tool.label,
                              description: tool.description,
                              risk: tool.risk,
                              source: tool.source,
                              scopes: tool.scopes,
                              schema: tool.schema,
                            })}
                          >
                            {ct("查看")}
                          </Button>
                        </div>
                      </article>
                    ))}
                  </div>
                </section>
              ))}
            </div>
          )}
        </>
      ) : null}

      <Dialog
        open={viewing !== null}
        onOpenChange={(open) => { if (!open) setViewing(null); }}
        title={viewing ? ct(viewing.label) : ct("工具详情")}
        width={560}
        align="top"
        footer={(
          <Button variant="secondary" data-testid="tool-detail-close" onClick={() => setViewing(null)}>{ct("关闭")}</Button>
        )}
      >
        {viewing ? (
          <div className={toolStyles.detail}>
            <div className={toolStyles.detailRow}>
              <b>{viewing.toolKey}</b>
              <span>{ct(RISK_LABELS[viewing.risk] ?? viewing.risk)}</span>
              <span>{ct("来源 {source}", { source: sourceLabel(viewing.source) })}</span>
            </div>
            <p className={styles.miniDesc}>
              {viewing.description || ct("暂无说明")}
            </p>
            <div className={toolStyles.detailRow}>
              <b>Scopes</b>
              {viewing.scopes.length
                ? viewing.scopes.map((scope) => (
                  <span key={scope} className={toolStyles.tag}>{scope}</span>
                ))
                : <span>{ct("无")}</span>}
            </div>
            <div>
              <div className={toolStyles.detailRow}><b>{ct("输入参数")}</b></div>
              <pre className={toolStyles.schema}>
                {JSON.stringify(viewing.schema ?? {}, null, 2)}
              </pre>
            </div>
          </div>
        ) : null}
      </Dialog>
      <Toast
        message={notice?.message ?? null}
        tone={notice?.tone}
        onClose={() => setNotice(null)}
      />
    </div>
  );
}

export function PluginsPanel({ agent }: PanelProps) {
  const ct = usePersonalizationShellT();
  const pluginsQuery = usePlugins();
  const togglePlugin = useTogglePlugin();
  const toolsQuery = useAgentTools(agent?.agentId ?? null);
  const saveAgentTools = useSetAgentTools(agent?.agentId ?? "");
  const canManagePlugins = useCan("admin:write");
  const [search, setSearch] = useState("");
  const [notice, setNotice] = useState<{
    message: string;
    tone: ToastTone;
  } | null>(null);

  if (!agent) return <NoExpert />;

  const runtimeReady = (pluginsQuery.data?.items ?? [])
    .some((plugin) => plugin.runtimeReady);
  const bindings = toolsQuery.data?.items ?? [];
  const needle = search.trim().toLowerCase();
  const plugins = (pluginsQuery.data?.items ?? []).filter((plugin) => {
    if (!needle) return true;
    return `${plugin.name} ${plugin.pluginId} ${plugin.tools.join(" ")}`
      .toLowerCase().includes(needle);
  });

  function instanceEnabled(plugin: { status: string }) {
    return plugin.status === "ready" || plugin.status === "enabled";
  }

  function enabledForAgent(plugin: { status: string; runtimeReady?: boolean; tools: string[] }) {
    if (!plugin.runtimeReady || plugin.status !== "ready" || plugin.tools.length === 0) {
      return false;
    }
    return plugin.tools.every((key) =>
      bindings.some((binding) => binding.toolKey === key && binding.enabled));
  }

  function toggleForAgent(
    plugin: { pluginId: string; name: string; tools: string[] }, next: boolean,
  ) {
    const keySet = new Set(plugin.tools);
    const seen = new Set<string>();
    const items = bindings.map((binding) => {
      if (!keySet.has(binding.toolKey)) {
        return { toolKey: binding.toolKey, enabled: binding.enabled };
      }
      seen.add(binding.toolKey);
      return { toolKey: binding.toolKey, enabled: next };
    });
    for (const key of plugin.tools) {
      if (!seen.has(key)) items.push({ toolKey: key, enabled: next });
    }
    saveAgentTools.mutate(items, {
      onSuccess: () => setNotice({
        message: next
          ? ct("已为专家启用「{name}」", { name: plugin.name })
          : ct("已停用专家插件「{name}」", { name: plugin.name }),
        tone: "success",
      }),
      onError: (cause) => setNotice({
        message: cause instanceof Error
          ? ct("插件开关失败：{error}", { error: cause.message })
          : ct("插件开关失败"),
        tone: "error",
      }),
    });
  }

  function enableInstance(plugin: { pluginId: string; name: string }) {
    togglePlugin.mutate(
      { pluginId: plugin.pluginId, enabled: true },
      {
        onSuccess: () => setNotice({
          message: ct("已启用实例插件「{name}」", { name: plugin.name }),
          tone: "success",
        }),
        onError: (cause) => setNotice({
          message: cause instanceof Error
            ? ct("启用实例失败：{error}", { error: cause.message })
            : ct("启用实例失败"),
          tone: "error",
        }),
      },
    );
  }

  return (
    <div className={toolStyles.panel}>
      <div className={toolStyles.toolbar}>
        <input
          className={toolStyles.search}
          type="search"
          aria-label={ct("搜索插件")}
          placeholder={ct("搜索插件名称、ID 或工具")}
          data-testid="plugins-search"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <span className={toolStyles.spacer} />
        <span className={toolStyles.meta}>
          {ct("{n} 个实例插件", {
            n: pluginsQuery.data?.items.length ?? 0,
          })}
        </span>
        {canManagePlugins ? (
          <Link to="/admin?tab=plugins">
            <Button size="sm" variant="outline">{ct("打开插件管理")}</Button>
          </Link>
        ) : null}
      </div>
      <div className={toolStyles.meta}>
        {ct("插件由实例统一安装；这里的开关只控制当前专家是否可使用该插件的工具。")}
      </div>
      {!runtimeReady ? (
        <div className={toolStyles.meta} data-testid="plugin-runtime-notice">
          {ct("插件运行时尚未就绪：当前没有可执行插件，工具不会被执行。")}
        </div>
      ) : null}
      <PanelState
        loading={pluginsQuery.isLoading}
        error={pluginsQuery.isError}
        onRetry={() => void pluginsQuery.refetch()}
      />
      {!pluginsQuery.isLoading && !pluginsQuery.isError ? (
        <>
          {plugins.length === 0 ? (
            <Empty
              title={needle ? ct("没有匹配的插件") : ct("还没有安装插件")}
              hint={needle
                ? ct("换个关键词试试。")
                : ct("到管理台「插件管理」安装后即可配置。")}
              action={needle || !canManagePlugins ? undefined : {
                label: ct("打开插件管理"),
                onClick: () => { window.location.href = "/admin?tab=plugins"; },
              }}
            />
          ) : (
            <div className={toolStyles.pluginsGrid}>
              {plugins.map((plugin) => (
                <article
                  key={plugin.pluginId}
                  className={toolStyles.pluginCard}
                  data-testid="personalization-plugin-card"
                >
                  <div className={toolStyles.pluginHead}>
                    <span className={toolStyles.icon}>🧩</span>
                    <span className={toolStyles.pluginIdentity}>
                      <b>{plugin.name}</b>
                      <span className={toolStyles.pluginMeta}>
                        <span>v{plugin.version}</span>
                        <StatusTag tone={instanceEnabled(plugin)
                          ? "green" : "neutral"}>
                          {plugin.runtimeReady
                            ? ct(instanceEnabled(plugin) ? "已启用" : "已停用")
                            : ct(instanceEnabled(plugin) ? "已登记" : "未启用")}
                        </StatusTag>
                        {plugin.signed ? <span>{ct("已签名")}</span> : null}
                      </span>
                    </span>
                    {plugin.runtimeReady ? (
                      <Switch
                        label={enabledForAgent(plugin)
                          ? ct("停用 {name}", { name: plugin.name })
                          : ct("启用 {name}", { name: plugin.name })}
                        testId="personalization-plugin-toggle"
                        checked={enabledForAgent(plugin)}
                        disabled={
                          plugin.status !== "ready"
                          || toolsQuery.isLoading
                          || saveAgentTools.isPending
                        }
                        onChange={(next) => toggleForAgent(plugin, next)}
                      />
                    ) : (
                      <StatusTag tone="neutral">{ct("运行时未开放")}</StatusTag>
                    )}
                  </div>
                    <p className={toolStyles.meta}>
                      {plugin.tools.length
                        ? ct("{n} 个工具", { n: plugin.tools.length })
                        : ct("未注册工具")}
                    </p>
                    <div className={toolStyles.toolChips}>
                      {plugin.tools.map((tool) => (
                        <span key={tool} className={toolStyles.toolChip}>{tool}</span>
                      ))}
                    </div>
                    <div className={toolStyles.pluginFoot}>
                      <code>{plugin.pluginId}</code>
                      <span className={toolStyles.spacer} />
                      {!instanceEnabled(plugin) && canManagePlugins ? (
                        <Button
                          size="sm"
                          variant="outline"
                          data-testid={`plugin-enable-instance-${plugin.pluginId}`}
                          loading={togglePlugin.isPending}
                          onClick={() => enableInstance(plugin)}
                        >
                          {ct("启用实例")}
                        </Button>
                      ) : null}
                      {plugin.permissions.length ? (
                        <span>{ct("权限 {n} 项", {
                          n: plugin.permissions.length,
                        })}</span>
                      ) : null}
                    </div>
                  </article>
                ))}
            </div>
          )}
        </>
      ) : null}
      <Toast
        message={notice?.message ?? null}
        tone={notice?.tone}
        onClose={() => setNotice(null)}
      />
    </div>
  );
}

export function ChannelsPanel({ agent }: PanelProps) {
  const ct = usePersonalizationShellT();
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
        {ct("一个通道只能路由到一个专家；打开表示「{name}」接收该通道消息。", {
          name: agent.name,
        })}
        <Link to="/channels"> {ct("打开通道管理")}</Link>
      </div>
      <PanelState
        loading={query.isLoading}
        error={query.isError}
        onRetry={() => void query.refetch()}
      />
      {!query.isLoading && !query.isError ? (
        items.length === 0 ? <Empty title={ct("还没有配置通道")} /> : (
          <div className={styles.cards}>
            {items.map((channel) => (
              <article key={channel.channelId} className={styles.miniCard}>
                <div className={styles.miniHead}>
                  <b>{channel.displayName}</b>
                  <StatusTag tone={channel.status === "active" ? "green" : "neutral"}>
                    {ct(channel.status === "active" ? "已启用" : "已停用")}
                  </StatusTag>
                  <span className={styles.spacer} />
                  <Switch
                    testId="personalization-channel-toggle"
                    label={channel.enabled
                      ? ct("解绑 {name}", { name: channel.displayName })
                      : ct("绑定 {name}", { name: channel.displayName })}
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
                    {ct("当前绑定：{name}", { name: channel.boundAgentName })}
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

export function KnowledgePanel({ agent }: PanelProps) {
  const ct = usePersonalizationShellT();
  const query = useKnowledgeBases();
  const update = useUpdateAgent();
  const canWrite = useCan("agent:write");
  const [selected, setSelected] = useState<string[]>([]);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    setSelected([...(agent?.knowledge ?? [])]);
  }, [agent?.agentId, agent?.knowledge]);

  if (!agent) return <NoExpert />;

  const items = query.data?.items ?? [];
  const agentId = agent.agentId;

  function toggle(kbId: string, next: boolean) {
    setSelected((current) => (
      next
        ? [...current.filter((id) => id !== kbId), kbId]
        : current.filter((id) => id !== kbId)
    ));
  }

  async function save() {
    setNotice(null);
    try {
      await update.mutateAsync({
        agentId,
        body: { knowledge: selected },
      });
      setNotice(ct("已保存专家默认知识库"));
    } catch (cause) {
      setNotice(cause instanceof Error
        ? ct("保存失败：{error}", { error: cause.message })
        : ct("保存失败"));
    }
  }

  return (
    <div className={styles.panel}>
      <div className={styles.panelNote}>
        {ct("这里是「{name}」的默认知识库；会话内可以临时增删，但不能超出这个范围。", {
          name: agent.name,
        })}
        <Link to="/knowledge"> {ct("打开知识库")}</Link>
      </div>
      <PanelState
        loading={query.isLoading}
        error={query.isError}
        onRetry={() => void query.refetch()}
      />
      {!query.isLoading && !query.isError ? (
        items.length === 0 ? <Empty title={ct("还没有知识库")} /> : (
          <div className={styles.cards}>
            {items.map((kb) => (
              <article key={kb.kbId} className={styles.miniCard}>
                <div className={styles.miniHead}>
                  <b>{kb.name}</b>
                  <span className={styles.spacer} />
                  <Switch
                    testId={`personalization-kb-${kb.kbId}`}
                    label={selected.includes(kb.kbId)
                      ? ct("移除 {name}", { name: kb.name })
                      : ct("加入 {name}", { name: kb.name })}
                    checked={selected.includes(kb.kbId)}
                    disabled={!canWrite || update.isPending}
                    onChange={(next) => toggle(kb.kbId, next)}
                  />
                </div>
                <span className={styles.miniMeta}>
                  {ct("{docs} 文档 · {chunks} 片段", {
                    docs: kb.docCount,
                    chunks: kb.chunkCount,
                  })}
                </span>
              </article>
            ))}
          </div>
        )
      ) : null}
      <div className={styles.panelNote}>
        <Button
          size="sm"
          data-testid="personalization-kb-save"
          loading={update.isPending}
          disabled={!canWrite}
          onClick={() => void save()}
        >
          {ct("保存默认知识库")}
        </Button>
        {notice ? <span className={styles.miniMeta}> {notice}</span> : null}
      </div>
    </div>
  );
}
