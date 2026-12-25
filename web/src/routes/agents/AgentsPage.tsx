/**
 * 专家 (docs/52 §4): 页头 + 我的专家/我的团队/发现专家 Tab + 过滤器行 +
 * 卡片/表格视图 + 右侧编辑抽屉. Teams and the market are real/placeholder
 * respectively — no fake cloud scopes.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import {
  Button,
  Chip,
  Dialog,
  Empty,
  ErrorState,
  FilterBar,
  Loading,
  Tabs,
  Toast,
  ViewToggle,
  type ToastTone,
} from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { expertText, useExpertT } from "@/lib/expertI18n";
import { TeamPanel } from "@/features/teams/components/TeamPanel";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import type { AgentBundle, AgentRow, AgentTemplate } from "@/lib/api/wire";
import { agents as agentsApi } from "@/lib/api/endpoints";
import {
  useAgents,
  useDeleteAgent,
  useImportAgentBundle,
  useImportAgentTemplate,
  usePublishAgent,
  useUpdateAgent,
} from "@/features/agents/api";
import {
  useExpertMarket,
  useInstallExpertMarket,
  useUninstallExpertMarket,
} from "@/features/skills/api";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import { AgentCard } from "./AgentCard";
import { AgentCreateDrawer } from "./AgentCreateDrawer";
import { DialogDelete, DialogPublish } from "./AgentDialogs";
import { AgentEditDrawer } from "./AgentEditDrawer";
import { AgentsTable } from "./AgentsTable";
import {
  AgentManageDrawers,
  type AgentManagePanel,
} from "./manage/AgentManageDrawers";
import { AgentWorkspaceDialog } from "./manage/AgentWorkspaceDialog";
import styles from "./AgentsPage.module.css";

type Tab = "mine" | "team" | "discover";
type Scope = "all" | "local" | "cloud" | "shared";
type View = "card" | "table";

function messageOf(error: unknown): string {
  if (error && typeof error === "object" && "details" in error) {
    const details = (error as { details?: Record<string, unknown> }).details;
    const missing = details?.missing;
    if (Array.isArray(missing) && missing.length > 0) {
      return expertText("缺少依赖：{list}", { list: missing.join("、") });
    }
  }
  return error instanceof Error ? error.message : expertText("操作失败");
}

export function AgentsPage() {
  const tr = useT();
  const ct = useExpertT();
  const query = useAgents();
  const canWrite = useCan("agent:write");
  const { user } = useSession();
  const userId = user?.userId ?? "";
  const publishAgent = usePublishAgent();
  const deleteAgent = useDeleteAgent();
  const updateAgent = useUpdateAgent();
  const installExpert = useInstallExpertMarket();
  const uninstallExpert = useUninstallExpertMarket();
  const [params, setParams] = useSearchParams();
  const [manageTarget, setManageTarget] = useState<{
    agent: AgentRow;
    panel: AgentManagePanel;
  } | null>(null);
  const [workspaceTarget, setWorkspaceTarget] = useState<AgentRow | null>(null);

  const tabParam = params.get("tab");
  const tab: Tab = tabParam === "team" || tabParam === "discover" ? tabParam : "mine";
  const scopeParam = params.get("scope");
  const scope: Scope =
    scopeParam === "local" || scopeParam === "cloud" || scopeParam === "shared"
      ? scopeParam
      : "all";
  const view: View = params.get("view") === "table" ? "table" : "card";
  const search = params.get("q") ?? "";

  function showNotice(message: string, tone: ToastTone = "success") {
    setNotice({ message, tone });
  }

  function setParam(key: string, value: string, fallback: string) {
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (!value || value === fallback) next.delete(key);
        else next.set(key, value);
        return next;
      },
      { replace: true },
    );
  }

  const [notice, setNotice] = useState<{
    message: string;
    tone: ToastTone;
  } | null>(null);
  const [expertSearch, setExpertSearch] = useState("");
  const [expertInstalling, setExpertInstalling] = useState<string | null>(null);
  const [pendingUninstall, setPendingUninstall] = useState<AgentRow | null>(null);
  const debouncedExpertSearch = useDebouncedValue(expertSearch, 300);
  const expertQuery = useExpertMarket(
    debouncedExpertSearch, "", tab === "discover",
  );
  const [createOpen, setCreateOpen] = useState(false);
  const [createTemplate, setCreateTemplate] = useState<string | null>(null);
  const [templateSearch, setTemplateSearch] = useState("");
  const [templateTag, setTemplateTag] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingSection, setEditingSection] = useState<"basic" | "test">("basic");
  const [pendingPublish, setPendingPublish] = useState<AgentRow | null>(null);
  const [pendingDelete, setPendingDelete] = useState<AgentRow | null>(null);
  const importFileRef = useRef<HTMLInputElement | null>(null);
  const templateFileRef = useRef<HTMLInputElement | null>(null);
  const importTemplate = useImportAgentTemplate();
  const importBundle = useImportAgentBundle();

  // Deep links from the chat rail: ?new=1 opens the create drawer, ?agent=<id>
  // opens that expert's edit drawer, then the params are consumed.
  useEffect(() => {
    const wantsCreate = params.get("new") === "1";
    const editId = params.get("agent");
    if (!wantsCreate && !editId) return;
    const next = new URLSearchParams(params);
    next.delete("new");
    next.delete("agent");
    setParams(next, { replace: true });
    if (wantsCreate) setCreateOpen(true);
    if (editId) setEditingId(editId);
  }, [params, setParams]);

  const agents = useMemo(() => query.data?.items ?? [], [query.data]);
  const templates = useMemo(() => query.data?.templates ?? [], [query.data]);
  const templateTags = useMemo(() => {
    const values = new Set<string>();
    for (const template of templates) {
      for (const tag of template.tags ?? []) values.add(tag);
    }
    return [...values];
  }, [templates]);
  const filteredTemplates = useMemo(() => {
    const needle = templateSearch.trim().toLowerCase();
    return templates.filter((template) => (
      (!templateTag || (template.tags ?? []).includes(templateTag))
      && (!needle
        || `${template.name} ${template.description} ${(template.tags ?? []).join(" ")}`
          .toLowerCase().includes(needle))
    ));
  }, [templates, templateSearch, templateTag]);
  const editing = useMemo(
    () => agents.find((agent) => agent.agentId === editingId) ?? null,
    [agents, editingId],
  );
  const ownedBy = (agent: AgentRow) => agent.createdBy === userId;
  const sharedCount = useMemo(
    () => agents.filter((agent) => agent.createdBy !== userId).length,
    [agents, userId],
  );
  const scoped = useMemo(
    () => (scope === "shared"
      ? agents.filter((agent) => agent.createdBy !== userId)
      : agents),
    [agents, scope, userId],
  );
  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return scoped;
    return scoped.filter((agent) =>
      `${agent.name} ${agent.agentId} ${agent.description ?? ""} ${agent.model ?? ""}`
        .toLowerCase()
        .includes(needle),
    );
  }, [scoped, search]);

  function openCreate() {
    setCreateTemplate(null);
    setCreateOpen(true);
  }

  async function importFromFile(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text()) as AgentBundle;
      const result = await importBundle.mutateAsync({ bundle: parsed });
      showNotice(
        result.hashMatched
          ? ct("已导入 {name}，能力快照一致", { name: result.name })
          : ct("已导入 {name}，外部引用未迁移", { name: result.name }),
      );
      openAgent(result.agentId);
    } catch (err) {
      showNotice(messageOf(err), "error");
    }
  }

  async function importTemplateFile(
    event: React.ChangeEvent<HTMLInputElement>,
  ) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text()) as Record<string, unknown>;
      const imported = await importTemplate.mutateAsync({ template: parsed });
      showNotice(ct("已导入模板「{name}」", { name: imported.name }));
    } catch (err) {
      showNotice(messageOf(err), "error");
    }
  }

  async function exportTemplate(template: AgentTemplate) {
    try {
      const envelope = await agentsApi.exportTemplate(template.id);
      const blob = new Blob([JSON.stringify(envelope, null, 2)], {
        type: "application/json;charset=utf-8",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${template.name || template.id}.template.json`;
      anchor.click();
      URL.revokeObjectURL(url);
      showNotice(ct("已导出模板「{name}」", { name: template.name }));
    } catch (err) {
      showNotice(messageOf(err), "error");
    }
  }

  function openAgent(agentId: string, section: "basic" | "test" = "basic") {
    setEditingSection(section);
    setEditingId(agentId);
  }

  async function confirmPublish() {
    if (!pendingPublish) return;
    try {
      const published = await publishAgent.mutateAsync(pendingPublish.agentId);
      showNotice(ct("已发布 {name} v{version}", { name: published.name, version: published.version }));
    } catch (err) {
      showNotice(messageOf(err), "error");
    } finally {
      setPendingPublish(null);
    }
  }

  async function confirmDelete() {
    if (!pendingDelete) return;
    try {
      await deleteAgent.mutateAsync(pendingDelete.agentId);
      showNotice(ct("已删除 {name}", { name: pendingDelete.name }));
      if (editingId === pendingDelete.agentId) setEditingId(null);
    } catch (err) {
      showNotice(messageOf(err), "error");
    } finally {
      setPendingDelete(null);
    }
  }

  async function toggleAgent(agent: AgentRow, next: boolean) {
    if (next && agent.status === "draft") {
      setPendingPublish(agent);
      return;
    }
    try {
      await updateAgent.mutateAsync({
        agentId: agent.agentId,
        body: { status: next ? "published" : "disabled" },
      });
      showNotice(next ? ct("已启用 {name}", { name: agent.name }) : ct("已停用 {name}", { name: agent.name }));
    } catch (err) {
      showNotice(messageOf(err), "error");
    }
  }

  async function installMarketExpert(slug: string, name: string) {
    setExpertInstalling(slug);
    try {
      const installed = await installExpert.mutateAsync(slug);
      showNotice(ct("已安装专家「{name}」", { name }));
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.set("tab", "mine");
          next.set("agent", installed.agentId);
          return next;
        },
        { replace: true },
      );
    } catch (err) {
      showNotice(messageOf(err), "error");
    } finally {
      setExpertInstalling(null);
    }
  }

  async function confirmUninstall() {
    if (!pendingUninstall) return;
    try {
      await uninstallExpert.mutateAsync(pendingUninstall.agentId);
      showNotice(ct("已卸载 {name}", { name: pendingUninstall.name }));
      if (editingId === pendingUninstall.agentId) setEditingId(null);
    } catch (err) {
      showNotice(messageOf(err), "error");
    } finally {
      setPendingUninstall(null);
    }
  }

  return (
    <PageShell
      title={tr("page.agents.title")}
      subtitle={tr("page.agents.subtitle")}
      actions={
        <>
          <Button size="sm" variant="outline" disabled title={ct("云端托管专家随 v1.1 接入")}>
            {ct("添加云端专家 · v1.1")}
          </Button>
          <Button size="sm" variant="outline" disabled title={ct("托管专家随 LTS 接入")}>
            {ct("新建托管专家 · LTS")}
          </Button>
        </>
      }
      tabs={
        <Tabs
          ariaLabel={ct("专家视图")}
          value={tab}
          onChange={(next) => setParam("tab", next, "mine")}
          items={[
            { key: "mine", label: tr("page.agents.tabMine") },
            { key: "team", label: tr("page.agents.tabTeam") },
            { key: "discover", label: tr("page.agents.tabDiscover") },
          ]}
        />
      }
    >
      <div className={styles.page}>

        {tab === "mine" ? (
          <>
            <FilterBar
              count={ct("共 {n} 个专家", { n: filtered.length })}
              testId="agents-filter"
              right={
                <>
                  <input
                    className={styles.search}
                    type="search"
                    aria-label={ct("搜索专家")}
                    placeholder={ct("搜索名称、ID 或模型")}
                    value={search}
                    onChange={(event) => setParam("q", event.target.value, "")}
                  />
                  <ViewToggle value={view} onChange={(next) => setParam("view", next, "card")} />
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => void query.refetch()}
                    loading={query.isFetching}
                  >
                    {ct("刷新")}
                  </Button>
                  <Button size="sm" data-testid="agent-new" disabled={!canWrite} onClick={openCreate}>
                    ＋ {tr("page.agents.new")}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="agent-import"
                    disabled={!canWrite}
                    loading={importBundle.isPending}
                    onClick={() => importFileRef.current?.click()}
                  >
                    {ct("导入 .poly")}
                  </Button>
                  <input
                    ref={importFileRef}
                    type="file"
                    accept="application/json,.json,.poly"
                    hidden
                    onChange={(event) => void importFromFile(event)}
                  />
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="agent-market-new"
                    onClick={() => setParam("tab", "discover", "mine")}
                  >
                    {ct("从专家市场新建")}
                  </Button>
                </>
              }
            >
              <Chip active={scope === "all"} onClick={() => setParam("scope", "all", "all")} count={agents.length}>
                {ct("全部")}
              </Chip>
              <Chip active={scope === "local"} onClick={() => setParam("scope", "local", "all")} count={agents.length}>
                {ct("本地")}
              </Chip>
              <Chip disabled title={ct("云端专家随 v1.1 接入")}>{ct("云端")}</Chip>
              <Chip
                active={scope === "shared"}
                onClick={() => setParam("scope", "shared", "all")}
                count={sharedCount}
              >
                {ct("共享")}
              </Chip>
            </FilterBar>

            {query.isLoading ? (
              <Loading label={tr("page.agents.loading")} />
            ) : query.isError ? (
              <ErrorState message={tr("page.agents.loadError")} onRetry={() => void query.refetch()} />
            ) : agents.length === 0 ? (
              <Empty
                title={tr("page.agents.emptyTitle")}
                hint={tr("page.agents.emptyHint")}
                action={canWrite ? { label: tr("page.agents.new"), onClick: openCreate } : undefined}
              />
            ) : scoped.length === 0 ? (
              <Empty
                title={tr("page.agents.emptySharedTitle")}
                hint={tr("page.agents.emptySharedHint")}
              />
            ) : filtered.length === 0 ? (
              <Empty
                title={tr("page.agents.noMatchTitle")}
                hint={tr("page.agents.noMatchHint")}
                action={{ label: tr("page.agents.clearSearch"), onClick: () => setParam("q", "", "") }}
              />
            ) : view === "table" ? (
              <AgentsTable
                agents={filtered}
                canWrite={canWrite}
                canManage={ownedBy}
                onOpen={(agent) => openAgent(agent.agentId)}
                onTest={(agent) => openAgent(agent.agentId, "test")}
                onPublish={setPendingPublish}
                onDelete={setPendingDelete}
              />
            ) : (
              <div className={styles.grid} data-testid="agents-grid">
                {filtered.map((agent) => (
                  <AgentCard
                    key={agent.agentId}
                    agent={agent}
                    canWrite={canWrite}
                    canManage={canWrite && ownedBy(agent)}
                    shared={!ownedBy(agent)}
                    onOpen={() => openAgent(agent.agentId)}
                    onTest={() => openAgent(agent.agentId, "test")}
                    onPublish={() => setPendingPublish(agent)}
                    onDelete={() => setPendingDelete(agent)}
                    onWorkspace={() => setWorkspaceTarget(agent)}
                    onRefresh={() => void query.refetch()}
                    onToggle={(next) => void toggleAgent(agent, next)}
                    onManage={(panel) => setManageTarget({ agent, panel })}
                    onUninstall={agent.market?.source === "expert-market"
                      ? () => setPendingUninstall(agent)
                      : undefined}
                  />
                ))}
              </div>
            )}
          </>
        ) : null}

        {tab === "team" ? <TeamPanel agents={agents} /> : null}

        {tab === "discover" ? (
          <>
            <FilterBar
              count={ct("共 {n} 个模板", { n: filteredTemplates.length })}
              testId="discover-filter"
              right={
                <>
                  <input
                    className={styles.search}
                    type="search"
                    aria-label={ct("搜索专家模板")}
                    placeholder={ct("搜索模板或标签")}
                    value={templateSearch}
                    onChange={(event) => setTemplateSearch(event.target.value)}
                  />
                  <Button
                    size="sm"
                    variant="outline"
                    loading={query.isFetching}
                    onClick={() => void query.refetch()}
                  >
                    {ct("刷新")}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="agent-template-import"
                    disabled={!canWrite}
                    loading={importTemplate.isPending}
                    onClick={() => templateFileRef.current?.click()}
                  >
                    {ct("导入模板")}
                  </Button>
                  <input
                    ref={templateFileRef}
                    type="file"
                    accept="application/json,.json"
                    hidden
                    onChange={(event) => void importTemplateFile(event)}
                  />
                </>
              }
            >
              <Chip active={!templateTag} onClick={() => setTemplateTag(null)}>
                {ct("全部")}
              </Chip>
              {templateTags.map((tag) => (
                <Chip
                  key={tag}
                  active={templateTag === tag}
                  onClick={() => setTemplateTag(tag)}
                >
                  {tag}
                </Chip>
              ))}
            </FilterBar>
            {filteredTemplates.length === 0 ? (
              <Empty
                title={templateSearch || templateTag ? ct("没有匹配的模板") : ct("暂无专家模板")}
                hint={ct("清空搜索或换一个标签试试。")}
              />
            ) : (
              <div className={styles.templateGrid} data-testid="discover-grid">
                {filteredTemplates.map((template) => (
                  <article
                    key={template.id}
                    className={styles.templateCard}
                    data-testid="agent-template-card"
                  >
                    <div className={styles.templateHead}>
                      <span className={styles.templateEmoji}>
                        {template.emoji || "✦"}
                      </span>
                      <div className={styles.templateTitle}>
                        <b>{template.name}</b>
                        <small>{template.model || ct("默认模型")}</small>
                      </div>
                    </div>
                    <p>{template.description}</p>
                    <pre className={styles.templatePrompt}>{template.systemPrompt}</pre>
                    {template.quickPrompts?.length ? (
                      <p className={styles.templateMeta}>
                        {ct("快捷提示：{list}", { list: template.quickPrompts.join(" / ") })}
                      </p>
                    ) : null}
                    {template.requiredTools?.length ? (
                      <p className={styles.templateMeta}>
                        {ct("所需工具：{list}", { list: template.requiredTools.join("、") })}
                      </p>
                    ) : null}
                    <div className={styles.templateFoot}>
                      <span>{template.tags.join(" · ")}</span>
                      <div className={styles.templateActions}>
                        <Button
                          size="sm"
                          variant="outline"
                          data-testid="agent-template-export"
                          onClick={() => void exportTemplate(template)}
                        >
                          {ct("导出")}
                        </Button>
                        <Button
                          size="sm"
                          data-testid="agent-template-use"
                          disabled={!canWrite}
                          onClick={() => {
                            setCreateTemplate(template.id);
                            setCreateOpen(true);
                          }}
                        >
                          {ct("使用模板")}
                        </Button>
                      </div>
                    </div>
                  </article>
                ))}
              </div>
            )}

            <section
              className={styles.expertMarketSection}
              data-testid="expert-market-section"
            >
              <div className={styles.expertMarketHead}>
                <div>
                  <b>{ct("专家市场")}</b>
                  <span>{ct("安装后创建专家，并自动装配其技能包。")}</span>
                </div>
                <input
                  className={styles.search}
                  type="search"
                  aria-label={ct("搜索专家市场")}
                  placeholder={ct("搜索专家或场景")}
                  data-testid="expert-market-search"
                  value={expertSearch}
                  onChange={(event) => setExpertSearch(event.target.value)}
                />
                <Button
                  size="sm"
                  variant="outline"
                  loading={expertQuery.isFetching}
                  onClick={() => void expertQuery.refetch()}
                >
                  {ct("刷新")}
                </Button>
              </div>
              {expertQuery.isLoading ? (
                <Loading label={ct("加载专家市场…")} />
              ) : expertQuery.isError ? (
                <ErrorState
                  message={ct("专家市场加载失败")}
                  onRetry={() => void expertQuery.refetch()}
                />
              ) : (expertQuery.data?.items ?? []).length === 0 ? (
                <Empty
                  title={expertSearch ? ct("没有匹配的专家包") : ct("专家市场暂无可安装条目")}
                  hint={expertSearch ? ct("换个关键词试试。") : ct("稍后重试或检查专家市场连接。")}
                />
              ) : (
                <div className={styles.templateGrid} data-testid="expert-market-grid">
                  {(expertQuery.data?.items ?? []).map((entry) => (
                    <article
                      key={entry.slug}
                      className={styles.templateCard}
                      data-testid="expert-market-card"
                    >
                      <div className={styles.templateHead}>
                        <span className={styles.templateEmoji}>
                          {entry.emoji || "🧩"}
                        </span>
                        <div className={styles.templateTitle}>
                          <b>{entry.name}</b>
                          <small>{entry.scene || ct("专家包")}</small>
                        </div>
                      </div>
                      <p>{entry.description || ct("暂无描述")}</p>
                      <div className={styles.templateFoot}>
                        <span>{ct("{n} 个技能", { n: entry.skillCount })}</span>
                        <Button
                          size="sm"
                          data-testid="expert-market-install"
                          disabled={!canWrite}
                          loading={expertInstalling === entry.slug}
                          onClick={() => void installMarketExpert(entry.slug, entry.name)}
                        >
                          {ct("安装为专家")}
                        </Button>
                      </div>
                    </article>
                  ))}
                </div>
              )}
            </section>
          </>
        ) : null}
      </div>

      <AgentManageDrawers
        agent={manageTarget?.agent ?? null}
        panel={manageTarget?.panel ?? null}
        onClose={() => setManageTarget(null)}
        onNotice={(message) => showNotice(message)}
        onError={(message) => showNotice(message, "error")}
      />

      <AgentWorkspaceDialog
        agent={workspaceTarget}
        onClose={() => setWorkspaceTarget(null)}
      />

      <Toast
        message={notice?.message ?? null}
        tone={notice?.tone}
        onClose={() => setNotice(null)}
      />

      <AgentCreateDrawer
        open={createOpen}
        onOpenChange={(open) => {
          setCreateOpen(open);
          if (!open) setCreateTemplate(null);
        }}
        templates={templates}
        canWrite={canWrite}
        initialTemplateId={createTemplate}
        onCreated={(agent) => {
          showNotice(ct("已创建草稿 {name}", { name: agent.name }));
          if (createTemplate) setEditingId(agent.agentId);
          setCreateTemplate(null);
        }}
      />

      <AgentEditDrawer
        agent={editing}
        open={editing !== null}
        initialSection={editingSection}
        onOpenChange={(open) => { if (!open) setEditingId(null); }}
        onNotice={(message) => showNotice(message)}
        onError={(message) => showNotice(message, "error")}
      />

      <Dialog
        open={pendingUninstall !== null}
        onOpenChange={(open) => { if (!open) setPendingUninstall(null); }}
        title={ct("卸载专家包")}
        description={ct("会删除该专家以及安装时创建的技能包。")}
        width={420}
        align="top"
        footer={(
          <>
            <Button
              variant="secondary"
              onClick={() => setPendingUninstall(null)}
            >
              {ct("取消")}
            </Button>
            <Button
              variant="danger"
              loading={uninstallExpert.isPending}
              data-testid="agent-uninstall-confirm"
              onClick={() => void confirmUninstall()}
            >
              {ct("卸载")}
            </Button>
          </>
        )}
      >
        <p>
          {ct("卸载「{name}」后，专家与其市场技能包都会被移除；已产生的历史会话不受影响。", { name: pendingUninstall?.name ?? "" })}
        </p>
      </Dialog>

      <DialogPublish
        agent={pendingPublish}
        loading={publishAgent.isPending}
        onCancel={() => setPendingPublish(null)}
        onConfirm={() => void confirmPublish()}
      />
      <DialogDelete
        agent={pendingDelete}
        loading={deleteAgent.isPending}
        onCancel={() => setPendingDelete(null)}
        onConfirm={() => void confirmDelete()}
      />
    </PageShell>
  );
}
