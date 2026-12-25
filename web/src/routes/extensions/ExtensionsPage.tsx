/** Compatibility route `/extensions`: plugin management reuses the admin console,
 * plus the global tool registry and per-expert tool bindings. */

import { useEffect, useState } from "react";
import { Navigate, useSearchParams } from "react-router";
import { Button, Empty, ErrorState, Loading, Switch, Tabs, useToastFeedback } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { connectivityText, useConnectivityT } from "@/lib/connectivityI18n";
import { useCan } from "@/lib/auth/permissions";
import type { AgentToolBinding } from "@/lib/api/wire";
import { useAgents } from "@/features/agents/api";
import {
  useAgentTools,
  useSetAgentTools,
  useSetToolGlobal,
  useTools,
} from "@/features/tools/api";
import { AdminPluginsTab } from "@/routes/admin/AdminPluginsTab";
import styles from "./ExtensionsPage.module.css";

type Tab = "plugins" | "tools" | "agent";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : connectivityText("操作失败");
}

function AgentToolsPanel({ onNotice }: { onNotice: (message: string) => void }) {
  const ct = useConnectivityT();
  const agentsQuery = useAgents();
  const [agentId, setAgentId] = useState<string | null>(null);
  const agents = agentsQuery.data?.items ?? [];
  const selected = agentId ?? agents[0]?.agentId ?? null;
  const query = useAgentTools(selected);
  const save = useSetAgentTools(selected ?? "");
  const canWrite = useCan("extension:write");
  const [draft, setDraft] = useState<AgentToolBinding[]>([]);

  useEffect(() => {
    if (query.data?.items) setDraft(query.data.items);
  }, [query.data]);

  if (agents.length === 0) {
    return <Empty title={ct("先在专家页创建一个专家")} />;
  }

  return (
    <>
      <select
        className={styles.select}
        data-testid="agent-select"
        value={selected ?? ""}
        onChange={(event) => setAgentId(event.target.value)}
      >
        {agents.map((agent) => (
          <option key={agent.agentId} value={agent.agentId}>{agent.name}</option>
        ))}
      </select>
      {query.isLoading ? <Loading label={ct("载入专家工具…")} /> : (
        <>
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead>
                <tr><th>{ct("工具")}</th><th style={{ width: 90 }}>{ct("启用")}</th></tr>
              </thead>
              <tbody>
                {draft.map((item) => (
                  <tr key={item.toolKey} data-testid="agent-tool-row">
                    <td className={styles.mono}>{item.toolKey}</td>
                    <td>
                      <Switch
                        testId="agent-tool-enabled"
                        label={ct("启用 {toolKey}", { toolKey: item.toolKey })}
                        checked={item.enabled}
                        disabled={!canWrite}
                        onChange={(next) =>
                          setDraft((rows) =>
                            rows.map((row) =>
                              row.toolKey === item.toolKey
                                ? { ...row, enabled: next }
                                : row,
                            ),
                          )}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Button
            size="sm"
            data-testid="agent-tools-save"
            disabled={!canWrite || !selected}
            loading={save.isPending}
            onClick={() => save.mutate(
              draft.map((item) => ({ toolKey: item.toolKey, enabled: item.enabled })),
              { onSuccess: () => onNotice(ct("已保存专家工具设置")) },
            )}
          >
            {ct("保存专家设置")}
          </Button>
        </>
      )}
    </>
  );
}

export function ExtensionsPage() {
  const tr = useT();
  const ct = useConnectivityT();
  const canWrite = useCan("extension:write");
  const toolsQuery = useTools();
  const setToolGlobal = useSetToolGlobal();
  const { setNotice, setError } = useToastFeedback();

  const [params, setParams] = useSearchParams();
  const tabParam = params.get("tab");
  const tab: Tab = (["plugins", "tools", "agent"] as const).includes(tabParam as never)
    ? (tabParam as Tab)
    : "plugins";
  const setTab = (next: Tab) => {
    const query = new URLSearchParams(params);
    if (next === "plugins") query.delete("tab");
    else query.set("tab", next);
    setParams(query, { replace: true });
  };

  const tools = toolsQuery.data?.items ?? [];
  if (tabParam === "skills") return <Navigate to="/skills" replace />;

  return (
    <PageShell
      title={tr("page.extensions.title")}
      subtitle={tr("page.extensions.subtitle")}
      tabs={
        <Tabs
          ariaLabel={ct("扩展视图")}
          value={tab}
          onChange={setTab}
          items={[
            { key: "plugins", label: ct("插件"), testId: "ext-tab-plugins" },
            { key: "tools", label: ct("工具"), testId: "ext-tab-tools" },
            { key: "agent", label: ct("专家工具"), testId: "ext-tab-agent" },
          ]}
        />
      }
    >
      <div className={styles.page}>
        {tab === "plugins" ? (
          <AdminPluginsTab onNotice={setNotice} onError={setError} />
        ) : null}

        {tab === "tools" ? (
          <section className={styles.panel}>
            <div className={styles.head}>
              <h2>{ct("工具注册表")}</h2>
              <span>{ct("{n} 个", { n: tools.length })}</span>
            </div>
            {toolsQuery.isLoading ? <Loading label={ct("载入工具…")} /> : toolsQuery.isError ? (
              <ErrorState message={ct("工具加载失败")} onRetry={() => void toolsQuery.refetch()} />
            ) : tools.length === 0 ? <Empty title={ct("暂无工具")} /> : (
              <div className={styles.tableWrap}>
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th>{ct("工具")}</th><th>{ct("说明")}</th><th>{ct("风险")}</th><th>{ct("来源")}</th>
                      <th style={{ width: 90 }}>{ct("全局启用")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {tools.map((tool) => (
                      <tr key={tool.toolKey} data-testid="tool-row">
                        <td className={styles.mono}>{tool.toolKey}</td>
                        <td className={styles.muted}>{tool.description}</td>
                        <td>
                          <span className={styles.badge}
                            style={{
                              background: tool.risk === "high" || tool.risk === "critical"
                                ? "var(--red-soft)" : "var(--surface-3)",
                              color: tool.risk === "high" || tool.risk === "critical"
                                ? "var(--red)" : "var(--text-3)",
                            }}>
                            {tool.risk}
                          </span>
                        </td>
                        <td className={styles.muted}>{tool.source}</td>
                        <td>
                          <Switch
                            testId="tool-enabled"
                            label={ct("全局启用 {toolKey}", { toolKey: tool.toolKey })}
                            checked={tool.enabledGlobal}
                            disabled={!canWrite}
                            onChange={(next) => setToolGlobal.mutate({
                              toolKey: tool.toolKey,
                              enabled: next,
                            }, {
                              onSuccess: () => setNotice(
                                ct(
                                  next ? "{toolKey} 全局启用" : "{toolKey} 全局停用",
                                  { toolKey: tool.toolKey },
                                ),
                              ),
                              onError: (err) => setError(messageOf(err)),
                            })}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        ) : null}

        {tab === "agent" ? (
          <section className={styles.panel}>
            <div className={styles.head}>
              <h2>{ct("专家工具设置")}</h2>
              <span>{ct("只缩小可用集合，不扩大策略")}</span>
            </div>
            <AgentToolsPanel onNotice={setNotice} />
          </section>
        ) : null}
      </div>
    </PageShell>
  );
}
