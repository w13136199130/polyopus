/** 个性化 · 子智能体：按专家新建/编辑/删除，或从分类目录安装。 */

import { useEffect, useMemo, useState } from "react";
import {
  Button, Dialog, ErrorState, Loading, Toast,
} from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { ApiError } from "@/lib/api/client";
import type {
  AgentRow, SubagentCatalogEntry, SubagentRow,
} from "@/lib/api/wire";
import {
  useCreateSubagent, useDeleteSubagent, useInstallSubagent,
  useSubagentCatalog, useSubagents, useUpdateSubagent, useUpgradeSubagent,
} from "@/features/subagents/api";
import { usePersonalizationSkillsT } from "@/lib/personalizationSkillsI18n";
import icons from "@/layouts/icons";
import { AgentModuleDialog } from "@/routes/agents/manage/AgentModuleDialog";
import styles from "./SubagentsPanel.module.css";

const EMOJIS = [
  "🤖", "🧭", "🔎", "🧑‍💻", "🧪", "🐛", "🔌", "🎨",
  "✍️", "📊", "🗄️", "📚", "📝", "🕵️", "📣", "🧩",
  "🎫", "🛡️", "📦", "🧯", "🚀", "🧠", "⚙️", "📋",
];

const COLORS = [
  "#E85075", "#2563EB", "#7C3AED", "#0891B2",
  "#059669", "#D97706", "#475569", "#DB2777",
];

const CATEGORY_ICONS: Record<string, keyof typeof icons> = {
  general: "spark",
  engineering: "terminal",
  design: "edit",
  data: "chart",
  research: "book",
  marketing: "send",
  product: "package",
  project: "folder",
  testing: "checks",
  security: "shield",
  finance: "chart",
  sales: "send",
  hr: "users",
  legal: "book",
  "supply-chain": "package",
  gis: "monitor",
  game: "puzzle",
  "paid-media": "chart",
  spatial: "cpu",
  specialized: "spark",
  support: "chat",
  ops: "sliders",
};

const EYE_ICON =
  "M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"
  + "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z";
const DOWNLOAD_ICON = "M12 3v12m0 0 5-5m-5 5-5-5M4 21h16";

type Notice = { message: string; tone: "success" | "error" };

function PanelNotice({ notice }: { notice: Notice | null }) {
  const [visible, setVisible] = useState(notice);
  useEffect(() => {
    setVisible(notice);
  }, [notice]);
  if (!visible) return null;
  return (
    <span data-testid="subagent-notice">
      <Toast
        message={visible.message}
        tone={visible.tone}
        onClose={() => setVisible(null)}
      />
    </span>
  );
}

function initialForm(row?: SubagentRow) {
  return {
    slug: row?.subagentId ?? "",
    name: row?.name ?? "",
    description: row?.description ?? "",
    emoji: row?.emoji || "🤖",
    color: row?.color || COLORS[0],
    instructions: row?.instructions ?? "",
  };
}

function SubagentEditor({
  agentId, row, onClose, onSaved,
}: {
  agentId: string;
  row?: SubagentRow;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const ct = usePersonalizationSkillsT();
  const create = useCreateSubagent(agentId);
  const update = useUpdateSubagent(agentId);
  const [form, setForm] = useState(() => initialForm(row));
  const [tab, setTab] = useState<"form" | "source">("form");
  const [emojiOpen, setEmojiOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const editing = Boolean(row);
  const pending = create.isPending || update.isPending;
  const complete = form.slug.trim() && form.name.trim()
    && form.description.trim() && form.instructions.trim();

  function patch(key: keyof typeof form, value: string) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  async function save() {
    setError(null);
    if (!complete) {
      setError(ct("标识、名称、描述和指令内容都是必填项。"));
      return;
    }
    try {
      if (row) {
        await update.mutateAsync({
          subagentId: row.subagentId,
          body: {
            name: form.name.trim(),
            description: form.description.trim(),
            emoji: form.emoji,
            color: form.color,
            instructions: form.instructions,
          },
        });
        onSaved(ct("已保存「{name}」", { name: form.name.trim() }));
      } else {
        await create.mutateAsync({
          slug: form.slug.trim().toLowerCase(),
          name: form.name.trim(),
          description: form.description.trim(),
          emoji: form.emoji,
          color: form.color,
          instructions: form.instructions,
        });
        onSaved(ct("已创建「{name}」", { name: form.name.trim() }));
      }
      onClose();
    } catch (cause) {
      if (cause instanceof ApiError && cause.code === "CONFLICT") {
        setError(ct("标识已被占用，换一个 slug 再试。"));
        return;
      }
      setError(cause instanceof Error ? cause.message : ct("保存失败"));
    }
  }

  const source = [
    "---",
    `slug: ${form.slug.trim().toLowerCase()}`,
    `name: ${form.name.trim()}`,
    `description: ${form.description.trim()}`,
    `emoji: ${form.emoji}`,
    `color: ${form.color}`,
    "---",
    "",
    form.instructions.trim(),
  ].join("\n");

  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct(editing ? "编辑子智能体" : "新增子智能体")}
      footer={(
        <>
          <span className={styles.editorHint}>
            {ct("保存后立即用于该专家的新委派")}
          </span>
          <span className={styles.spacer} />
          <Button variant="secondary" onClick={onClose} disabled={pending}>
            {ct("取消")}
          </Button>
          <Button
            data-testid="subagent-save"
            loading={pending}
            disabled={!complete}
            onClick={() => void save()}
          >
            {ct(editing ? "保存" : "创建")}
          </Button>
        </>
      )}
    >
      <div
        className={styles.editorTabs}
        role="tablist"
        aria-label={ct("编辑方式")}
      >
        <button
          type="button"
          role="tab"
          aria-selected={tab === "form"}
          className={`${styles.editorTab} ${tab === "form" ? styles.editorTabOn : ""}`}
          onClick={() => setTab("form")}
        >
          {ct("表单")}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "source"}
          className={`${styles.editorTab} ${tab === "source" ? styles.editorTabOn : ""}`}
          onClick={() => setTab("source")}
        >
          {ct("源码")}
        </button>
      </div>
      {error ? (
        <p className={styles.editorError} data-testid="subagent-form-error">
          {error}
        </p>
      ) : null}

      {tab === "source" ? (
        <div className={styles.sourcePane}>
          <p className={styles.fieldHint}>
            {ct("这是保存后的 Markdown 投影，只读；修改请切回「表单」。")}
          </p>
          <pre className={styles.source} data-testid="subagent-source">
            {source}
          </pre>
        </div>
      ) : (
        <div className={styles.form}>
          <label className={styles.field}>
            <span className={styles.fieldLabel}>{ct("标识（Slug）")}<i>*</i></span>
            <input
              data-testid="subagent-slug"
              value={form.slug}
              disabled={editing}
              placeholder={ct("例如：research-assistant")}
              onChange={(event) => patch(
                "slug",
                event.target.value.toLowerCase().replace(/[^a-z0-9_-]/g, ""),
              )}
            />
            <span className={styles.fieldHint}>
              {ct("仅小写字母、数字、连字符和下划线；创建后不可修改。")}
            </span>
          </label>
          <label className={styles.field}>
            <span className={styles.fieldLabel}>{ct("名称")}<i>*</i></span>
            <input
              data-testid="subagent-name"
              value={form.name}
              placeholder={ct("显示名称")}
              onChange={(event) => patch("name", event.target.value)}
            />
          </label>
          <label className={styles.field}>
            <span className={styles.fieldLabel}>{ct("描述")}<i>*</i></span>
            <textarea
              data-testid="subagent-description"
              value={form.description}
              rows={3}
              placeholder={ct("简要说明这个子智能体的用途")}
              onChange={(event) => patch("description", event.target.value)}
            />
          </label>

          <div className={styles.field}>
            <span className={styles.fieldLabel}>Emoji</span>
            <div className={styles.emojiRow}>
              <button
                type="button"
                className={styles.emojiButton}
                data-testid="subagent-emoji"
                onClick={() => setEmojiOpen((open) => !open)}
              >
                <span className={styles.emojiPreview}>{form.emoji || "＋"}</span>
                {ct("选择 Emoji")}
              </button>
              {emojiOpen ? (
                <div className={styles.emojiPop}>
                  {EMOJIS.map((emoji) => (
                    <button
                      key={emoji}
                      type="button"
                      className={styles.emojiOption}
                      onClick={() => {
                        patch("emoji", emoji);
                        setEmojiOpen(false);
                      }}
                    >
                      {emoji}
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
            <span className={styles.fieldHint}>{ct("用于卡片和委派事件展示。")}</span>
          </div>

          <div className={styles.field}>
            <span className={styles.fieldLabel}>{ct("配色")}</span>
            <div className={styles.colorRow}>
              {COLORS.map((color) => (
                <button
                  key={color}
                  type="button"
                  className={`${styles.swatch} ${
                    form.color.toLowerCase() === color.toLowerCase()
                      ? styles.swatchOn : ""
                  }`}
                  style={{ background: color }}
                  aria-label={ct("选择颜色 {color}", { color })}
                  onClick={() => patch("color", color)}
                />
              ))}
              <label className={styles.customColor}>
                <input
                  type="color"
                  value={form.color}
                  onChange={(event) => patch("color", event.target.value)}
                />
                <span>{form.color}</span>
              </label>
            </div>
          </div>

          <label className={styles.field}>
            <span className={styles.fieldLabel}>{ct("指令内容")}<i>*</i></span>
            <textarea
              data-testid="subagent-instructions"
              className={styles.instructions}
              value={form.instructions}
              rows={12}
              placeholder={ct("# 我的子智能体\n\n说明角色、边界和输出格式。")}
              onChange={(event) => patch("instructions", event.target.value)}
            />
            <span className={styles.fieldHint}>
              {ct("父专家委派时会把这部分作为子智能体的系统指令。")}
            </span>
          </label>
        </div>
      )}
    </AgentModuleDialog>
  );
}

function SubagentDetail({
  entry, categoryLabel, installed, canWrite, installing, onClose, onInstall,
}: {
  entry: SubagentCatalogEntry;
  categoryLabel: string;
  installed: boolean;
  canWrite: boolean;
  installing: boolean;
  onClose: () => void;
  onInstall: (entry: SubagentCatalogEntry) => void;
}) {
  const ct = usePersonalizationSkillsT();
  return (
    <AgentModuleDialog
      open
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={ct("查看子智能体")}
      footer={(
        <>
          <span className={styles.editorHint}>
            {installed
              ? ct("已安装到当前专家")
              : ct("目录：{label}", { label: categoryLabel })}
          </span>
          <span className={styles.spacer} />
          <Button
            variant="secondary"
            data-testid="subagent-view-close"
            onClick={onClose}
          >
            {ct("关闭")}
          </Button>
          {installed ? null : (
            <Button
              data-testid="subagent-view-install"
              className={styles.installButton}
              loading={installing}
              disabled={!canWrite}
              onClick={() => onInstall(entry)}
            >
              <svg
                className={styles.btnIcon}
                viewBox="0 0 24 24"
                aria-hidden="true"
              >
                <path d={DOWNLOAD_ICON} />
              </svg>
              {ct("安装")}
            </Button>
          )}
        </>
      )}
    >
      <div className={styles.detailHead}>
        <div
          className={styles.detailAvatar}
          style={{
            background: `color-mix(in srgb, ${entry.color} 16%, var(--surface))`,
          }}
        >
          {entry.emoji || entry.name.slice(0, 1)}
        </div>
        <div className={styles.detailIdentity}>
          <b>{entry.name}</b>
          <span>{categoryLabel}</span>
        </div>
      </div>
      <div className={styles.detailMeta}>
        <div>
          <span className={styles.detailLabel}>{ct("标识（Slug）")}</span>
          <code>{entry.slug}</code>
        </div>
        <div>
          <span className={styles.detailLabel}>{ct("来源")}</span>
          <span>{ct("内置目录")}</span>
        </div>
        <div>
          <span className={styles.detailLabel}>{ct("配色")}</span>
          <span className={styles.detailColor}>
            <i style={{ background: entry.color }} />
            {entry.color}
          </span>
        </div>
      </div>
      <section className={styles.detailSection}>
        <h4>{ct("描述")}</h4>
        <p>{entry.description}</p>
      </section>
      <section className={styles.detailSection}>
        <h4>{ct("指令内容")}</h4>
        <pre
          className={styles.detailInstructions}
          data-testid="subagent-view-instructions"
        >
          {entry.instructions}
        </pre>
      </section>
    </AgentModuleDialog>
  );
}

export function SubagentsPanel({ agent }: { agent: AgentRow | null }) {
  const ct = usePersonalizationSkillsT();
  const canWrite = useCan("agent:write");
  const query = useSubagents(agent?.agentId ?? null);
  const catalogQuery = useSubagentCatalog();
  const install = useInstallSubagent(agent?.agentId ?? "");
  const upgrade = useUpgradeSubagent(agent?.agentId ?? "");
  const remove = useDeleteSubagent(agent?.agentId ?? "");
  const [view, setView] = useState("installed");
  const [search, setSearch] = useState("");
  const [editor, setEditor] = useState<{ row?: SubagentRow } | null>(null);
  const [viewing, setViewing] = useState<SubagentCatalogEntry | null>(null);
  const [deleting, setDeleting] = useState<SubagentRow | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);

  const installed = useMemo(
    () => query.data?.items ?? [],
    [query.data],
  );
  const installedCatalogIds = useMemo(
    () => new Set(installed.map((item) => item.catalogId).filter(Boolean)),
    [installed],
  );
  const needle = search.trim().toLowerCase();
  const matches = (value: string) => !needle || value.toLowerCase().includes(needle);
  const visibleInstalled = installed.filter(
    (item) => matches(`${item.name} ${item.description} ${item.subagentId}`),
  );
  const categories = catalogQuery.data?.categories ?? [];
  const catalogItems = (catalogQuery.data?.items ?? []).filter((item) => (
    (view === "all" || view === item.category)
    && matches(`${item.name} ${item.description} ${item.slug}`)
  ));

  if (!agent) {
    return (
      <div className={styles.panel}>
        <ErrorState message={ct("先选择一个专家，再配置它的子智能体。")} />
      </div>
    );
  }

  function installEntry(entry: SubagentCatalogEntry) {
    install.mutate(entry.catalogId, {
      onSuccess: () => setNotice({
        message: ct("已安装「{name}」", { name: entry.name }), tone: "success",
      }),
      onError: (cause) => setNotice({
        message: cause instanceof Error
          ? ct("安装失败：{message}", { message: cause.message })
          : ct("安装失败"),
        tone: "error",
      }),
    });
  }

  return (
    <div className={styles.panel} data-testid="subagents-panel">
      <div className={styles.toolbar}>
        <div className={styles.searchBox}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="11" cy="11" r="7" />
            <path d="M20 20l-4-4" />
          </svg>
          <input
            data-testid="subagent-search"
            value={search}
            placeholder={ct("搜索子智能体…")}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <button
          type="button"
          className={styles.newButton}
          data-testid="subagent-new"
          disabled={!canWrite}
          onClick={() => setEditor({})}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d={icons.plus} />
          </svg>
          {ct("新增子智能体")}
        </button>
      </div>

      <PanelNotice notice={notice} />

      <div
        className={styles.tabs}
        role="tablist"
        aria-label={ct("子智能体视图")}
      >
        <button
          type="button"
          role="tab"
          aria-selected={view === "installed"}
          data-testid="subagent-tab-installed"
          className={`${styles.tab} ${view === "installed" ? styles.tabOn : ""}`}
          onClick={() => setView("installed")}
        >
          <svg className={styles.tabIcon} viewBox="0 0 24 24" aria-hidden="true">
            <path d={icons.checks} />
          </svg>
          {ct("已安装")}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={view === "all"}
          data-testid="subagent-tab-all"
          className={`${styles.tab} ${view === "all" ? styles.tabOn : ""}`}
          onClick={() => setView("all")}
        >
          <svg className={styles.tabIcon} viewBox="0 0 24 24" aria-hidden="true">
            <path d={icons.grid} />
          </svg>
          {ct("全部分类")}
        </button>
        {categories.map((category) => (
          <button
            key={category.key}
            type="button"
            role="tab"
            aria-selected={view === category.key}
            data-testid={`subagent-tab-${category.key}`}
            className={`${styles.tab} ${
              view === category.key ? styles.tabOn : ""
            }`}
            onClick={() => setView(category.key)}
          >
            <svg className={styles.tabIcon} viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons[CATEGORY_ICONS[category.key] ?? "grid"]} />
            </svg>
            {ct(category.label)}
            <span className={styles.tabCount}>({category.count})</span>
          </button>
        ))}
      </div>

      {view === "installed" ? (
        query.isLoading ? (
          <Loading label={ct("载入子智能体…")} />
        ) : query.isError ? (
          <ErrorState
            message={ct("子智能体加载失败")}
            onRetry={() => void query.refetch()}
          />
        ) : visibleInstalled.length === 0 ? (
          <div className={styles.empty}>
            <b>{needle ? ct("没有匹配的子智能体") : ct("还没有子智能体")}</b>
            <span>
              {needle
                ? ct("换个关键词试试。")
                : ct("从「全部分类」安装一个，或用右上角新建。")}
            </span>
          </div>
        ) : (
          <div className={styles.grid}>
            {visibleInstalled.map((item) => (
              <article
                key={item.subagentId}
                className={styles.card}
                data-testid="subagent-card"
                data-slug={item.subagentId}
                style={{ borderTopColor: item.color || "transparent" }}
              >
                <div
                  className={styles.avatar}
                  style={{
                    background: item.color
                      ? `color-mix(in srgb, ${item.color} 16%, var(--surface))`
                      : undefined,
                  }}
                >
                  {item.emoji || item.name.slice(0, 1)}
                </div>
                <div className={styles.cardMain}>
                  <div className={styles.cardHead}>
                    <b>{item.name}</b>
                    <span className={styles.installedMark} title={ct("已安装")}>
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d={icons.checks} />
                      </svg>
                    </span>
                  </div>
                  <p className={styles.cardDesc}>{item.description}</p>
                  <div className={styles.cardFoot}>
                    <code title={item.subagentId}>{item.subagentId}</code>
                    {item.upgradeAvailable && (
                      <button
                        type="button"
                        className={styles.iconButton}
                        data-testid={`subagent-upgrade-${item.subagentId}`}
                        title={ct("目录已更新，点击升级")}
                        aria-label={ct("升级 {name}", { name: item.name })}
                        disabled={!canWrite}
                        onClick={() => {
                          upgrade.mutate(item.subagentId, {
                            onSuccess: () => setNotice({
                              message: ct("已升级「{name}」到当前目录版本", {
                                name: item.name,
                              }),
                              tone: "success",
                            }),
                            onError: (cause) => setNotice({
                              message: cause instanceof ApiError
                                ? ct("升级失败：{message}", {
                                  message: cause.message,
                                })
                                : ct("升级失败"),
                              tone: "error",
                            }),
                          });
                        }}
                      >
                        <svg viewBox="0 0 24 24" aria-hidden="true">
                          <path d={icons.refresh} />
                        </svg>
                      </button>
                    )}
                    <button
                      type="button"
                      className={styles.iconButton}
                      data-testid={`subagent-edit-${item.subagentId}`}
                      title={ct("编辑")}
                      aria-label={ct("编辑 {name}", { name: item.name })}
                      disabled={!canWrite}
                      onClick={() => setEditor({ row: item })}
                    >
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d={icons.edit} />
                      </svg>
                    </button>
                    <button
                      type="button"
                      className={`${styles.iconButton} ${styles.iconDanger}`}
                      data-testid={`subagent-delete-${item.subagentId}`}
                      title={ct("删除")}
                      aria-label={ct("删除 {name}", { name: item.name })}
                      disabled={!canWrite}
                      onClick={() => setDeleting(item)}
                    >
                      <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d={icons.trash} />
                      </svg>
                    </button>
                  </div>
                </div>
              </article>
            ))}
          </div>
        )
      ) : catalogQuery.isLoading ? (
        <Loading label={ct("载入子智能体目录…")} />
      ) : catalogQuery.isError ? (
        <ErrorState
          message={ct("子智能体目录加载失败")}
          onRetry={() => void catalogQuery.refetch()}
        />
      ) : catalogItems.length === 0 ? (
        <div className={styles.empty}>
          <b>{ct("没有匹配的目录条目")}</b>
          <span>{ct("换个分类或关键词试试。")}</span>
        </div>
      ) : (
        <div className={styles.grid}>
          {catalogItems.map((entry) => {
            const already = installedCatalogIds.has(entry.catalogId);
            return (
              <article
                key={entry.catalogId}
                className={`${styles.card} ${styles.catalogCard}`}
                data-testid="subagent-catalog-card"
                data-slug={entry.catalogId}
                style={{ borderTopColor: entry.color }}
              >
                <div
                  className={styles.avatar}
                  style={{
                    background: `color-mix(in srgb, ${entry.color} 16%, var(--surface))`,
                  }}
                >
                  {entry.emoji}
                </div>
                <div className={styles.cardMain}>
                  <div className={styles.cardHead}>
                    <b>{entry.name}</b>
                  </div>
                  <p className={styles.cardDesc}>{entry.description}</p>
                  <div className={styles.cardFoot}>
                    <code title={entry.slug}>{entry.slug}</code>
                    <Button
                      size="sm"
                      variant="outline"
                      className={styles.cardAction}
                      data-testid={`subagent-view-${entry.catalogId}`}
                      onClick={() => setViewing(entry)}
                    >
                      <svg
                        className={styles.btnIcon}
                        viewBox="0 0 24 24"
                        aria-hidden="true"
                      >
                        <path d={EYE_ICON} />
                      </svg>
                      {ct("查看")}
                    </Button>
                    {already ? (
                      <span className={styles.installedAction}>
                        <svg
                          className={styles.btnIcon}
                          viewBox="0 0 24 24"
                          aria-hidden="true"
                        >
                          <path d={icons.checks} />
                        </svg>
                        {ct("已安装")}
                      </span>
                    ) : (
                      <Button
                        size="sm"
                        className={`${styles.installButton} ${styles.cardAction}`}
                        data-testid={`subagent-install-${entry.catalogId}`}
                        loading={install.isPending
                          && install.variables === entry.catalogId}
                        disabled={!canWrite || install.isPending}
                        onClick={() => installEntry(entry)}
                      >
                        <svg
                          className={styles.btnIcon}
                          viewBox="0 0 24 24"
                          aria-hidden="true"
                        >
                          <path d={DOWNLOAD_ICON} />
                        </svg>
                        {ct("安装")}
                      </Button>
                    )}
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {editor ? (
        <SubagentEditor
          agentId={agent.agentId}
          row={editor.row}
          onClose={() => setEditor(null)}
          onSaved={(message) => setNotice({ message, tone: "success" })}
        />
      ) : null}

      {viewing ? (
        <SubagentDetail
          entry={viewing}
          categoryLabel={ct(categories.find(
            (item) => item.key === viewing.category,
          )?.label ?? viewing.category)}
          installed={installedCatalogIds.has(viewing.catalogId)}
          canWrite={canWrite}
          installing={install.isPending
            && install.variables === viewing.catalogId}
          onClose={() => setViewing(null)}
          onInstall={(entry) => {
            install.mutate(entry.catalogId, {
              onSuccess: () => {
                setViewing(null);
                setNotice({
                  message: ct("已安装「{name}」", { name: entry.name }),
                  tone: "success",
                });
              },
              onError: (cause) => setNotice({
                message: cause instanceof Error
                  ? ct("安装失败：{message}", { message: cause.message })
                  : ct("安装失败"),
                tone: "error",
              }),
            });
          }}
        />
      ) : null}

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) setDeleting(null); }}
        title={ct("删除子智能体")}
        description={deleting
          ? ct("删除「{name}」后，所有会话都不能再委派它。", {
            name: deleting.name,
          })
          : undefined}
        width={420}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>
              {ct("取消")}
            </Button>
            <Button
              variant="danger"
              loading={remove.isPending}
              data-testid="subagent-delete-confirm"
              onClick={() => {
                if (!deleting) return;
                const target = deleting;
                remove.mutate(target.subagentId, {
                  onSuccess: () => {
                    setDeleting(null);
                    setNotice({
                      message: ct("已删除「{name}」", { name: target.name }),
                      tone: "success",
                    });
                  },
                  onError: (cause) => {
                    setDeleting(null);
                    setNotice({
                      message: cause instanceof Error
                        ? ct("删除失败：{message}", { message: cause.message })
                        : ct("删除失败"),
                      tone: "error",
                    });
                  },
                });
              }}
            >
              {ct("删除")}
            </Button>
          </>
        )}
      >
        <p>{ct("该操作只影响当前专家；其他专家的子智能体不受影响。")}</p>
      </Dialog>
    </div>
  );
}
