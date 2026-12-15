/** 个性化 · 技能：已安装 / 内置 / 市场 / 技能包（Octop 式子页）。 */

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router";
import {
  Button, Dialog, Drawer, Empty, ErrorState, Loading, StatusTag, Switch, Table,
  Tabs, Toast, ViewToggle, type Column, type ToastTone, type ViewMode,
} from "@/components/ui";
import type { Skill, SkillMarketEntry } from "@/lib/api/wire";
import {
  useAgentSkills,
  useCatalogSkill,
  useDeletePackSkill,
  useInstallMarketEntry,
  useSetCatalogSkillEnabled,
  useSetAgentSkills,
  useSkillCatalog,
  useSkillMarket,
  useSkillPacks,
} from "@/features/skills/api";
import { useAgents } from "@/features/agents/api";
import { MarkdownView } from "@/components/markdown/MarkdownView";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import icons from "@/layouts/icons";
import { SkillIcon } from "@/features/skills/SkillIcon";
import {
  skillDisplayDescription, skillDisplayName,
} from "@/features/skills/display";
import styles from "./PersonalizationPage.module.css";

type SkillSub = "installed" | "builtin" | "market" | "packs";
type MarketCategory = "recommended" | "trending" | "downloads" | "newest";

const SUB_TABS: Array<[SkillSub, string]> = [
  ["installed", "已安装技能"],
  ["builtin", "内置技能"],
  ["market", "技能市场"],
  ["packs", "技能包"],
];

const MARKET_CATEGORIES: Array<[MarketCategory, string]> = [
  ["recommended", "为你推荐"],
  ["trending", "近期飙升"],
  ["downloads", "下载热榜"],
  ["newest", "最近上新"],
];

function ReadonlyField({
  label, value, testId, mono, multiline, action,
}: {
  label: string;
  value: string;
  testId?: string;
  mono?: boolean;
  multiline?: boolean;
  action?: ReactNode;
}) {
  return (
    <div className={styles.skillField}>
      <div className={styles.skillFieldHead}>
        <span className={styles.skillFieldLabel}>{label}</span>
        {action}
      </div>
      <div
        className={`${styles.skillFieldValue} ${mono ? styles.skillFieldMono : ""} ${
          multiline ? styles.skillFieldMultiline : ""
        }`}
        data-testid={testId}
      >
        {value || "—"}
      </div>
    </div>
  );
}

function SkillCard({
  skill, builtin, onOpen, onToggle, onDelete, deleteLabel, selectable, selected,
  onSelect,
}: {
  skill: Skill;
  builtin: boolean;
  onOpen: () => void;
  onToggle: (enabled: boolean) => void;
  onDelete?: () => void;
  /** "移除" for assembly drafts, "卸载" for this expert's installed list. */
  deleteLabel?: string;
  selectable?: boolean;
  selected?: boolean;
  onSelect?: (selected: boolean) => void;
}) {
  const enabled = skill.enabled !== false;
  return (
    <article
      className={`${styles.skillCard} ${!enabled ? styles.builtinOff : ""}`}
      data-testid={builtin ? "builtin-skill-card" : "installed-skill-card"}
      role="button"
      tabIndex={0}
      onClick={onOpen}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") onOpen();
      }}
    >
      <div className={styles.skillCardHead}>
        {selectable ? (
          <label
            className={styles.skillSelect}
            onClick={(event) => event.stopPropagation()}
          >
            <input
              type="checkbox"
              data-testid="agent-skill-check"
              aria-label={skillDisplayName(skill)}
              checked={Boolean(selected)}
              onChange={(event) => onSelect?.(event.target.checked)}
            />
          </label>
        ) : null}
        <SkillIcon name={skillDisplayName(skill)} emoji={skill.emoji} size={38} />
        <div className={styles.skillCardTitle}>
          <b>{skillDisplayName(skill)}</b>
          <div className={styles.skillCardTags}>
            <StatusTag tone="neutral">{builtin ? "内置" : "技能包"}</StatusTag>
            <StatusTag tone={enabled ? "green" : "neutral"}>
              {enabled ? "已启用" : "已停用"}
            </StatusTag>
            {selectable && selected ? (
              <StatusTag tone="blue">已装配</StatusTag>
            ) : null}
          </div>
        </div>
      </div>
      <p className={styles.skillCardDesc}>
        {skillDisplayDescription(skill) || "暂无描述"}
      </p>
      <div className={styles.skillCardFoot}>
        <Button
          size="sm"
          variant="ghost"
          data-testid={builtin ? "builtin-skill-detail" : "installed-skill-detail"}
          onClick={(event) => {
            event.stopPropagation();
            onOpen();
          }}
        >
          查看详情
        </Button>
        <span className={styles.spacer} />
        <Button
          size="sm"
          variant={enabled ? "outline" : "primary"}
          data-testid={`${builtin ? "builtin" : "installed"}-toggle-${skill.skillId}`}
          onClick={(event) => {
            event.stopPropagation();
            onToggle(!enabled);
          }}
        >
          {enabled ? "停用" : "启用"}
        </Button>
        {onDelete ? (
          <Button
            size="sm"
            variant="outlineDanger"
            data-testid={`installed-delete-${skill.skillId}`}
            onClick={(event) => {
              event.stopPropagation();
              onDelete();
            }}
          >
            {deleteLabel ?? (selectable ? "移除" : "卸载")}
          </Button>
        ) : null}
      </div>
    </article>
  );
}

export function SkillsPanel({
  expertId, embedded = false, hideExpertBar = false, catalogBindings = true,
}: {
  /** When provided, the panel manages assembly for this expert. */
  expertId?: string;
  /** Embedded in the expert card ⋯ modal: no expert chips, no page links. */
  embedded?: boolean;
  /** The parent page owns a shared expert selector. */
  hideExpertBar?: boolean;
  /** Show the whole library with checkboxes; off = only this expert's bindings. */
  catalogBindings?: boolean;
} = {}) {
  const manageBindings = Boolean(expertId);
  const draftBindingsMode = manageBindings && catalogBindings;
  const catalogQuery = useSkillCatalog();
  const packsQuery = useSkillPacks();
  const installMutation = useInstallMarketEntry();
  const setEnabled = useSetCatalogSkillEnabled();
  const deleteSkill = useDeletePackSkill();
  const agentsQuery = useAgents();
  const agents = useMemo(
    () => agentsQuery.data?.items ?? [],
    [agentsQuery.data],
  );
  const [selectedExpertId, setSelectedExpertId] = useState<string | null>(
    expertId ?? null,
  );
  useEffect(() => {
    if (expertId) {
      setSelectedExpertId(expertId);
      return;
    }
    if (agents.length === 0) return;
    if (!selectedExpertId || !agents.some((agent) => agent.agentId === selectedExpertId)) {
      setSelectedExpertId(agents[0].agentId);
    }
  }, [agents, selectedExpertId, expertId]);
  const selectedExpert = agents.find(
    (agent) => agent.agentId === selectedExpertId,
  ) ?? null;
  const agentSkillsQuery = useAgentSkills(selectedExpertId);
  const setAgentSkills = useSetAgentSkills(selectedExpertId ?? "");
  const [draftBindings, setDraftBindings] = useState<string[]>([]);
  const [draftEnabled, setDraftEnabled] = useState<Record<string, boolean>>({});
  useEffect(() => {
    if (!manageBindings) return;
    const items = agentSkillsQuery.data?.items ?? [];
    setDraftBindings(items.map((item) => item.skillId));
    setDraftEnabled(
      Object.fromEntries(items.map((item) => [item.skillId, item.enabled])),
    );
  }, [manageBindings, agentSkillsQuery.data]);
  const [sub, setSub] = useState<SkillSub>("installed");
  const [marketCategory, setMarketCategory] =
    useState<MarketCategory>("recommended");
  const categoryIndex = MARKET_CATEGORIES.findIndex(
    ([key]) => key === marketCategory,
  );
  const [query, setQuery] = useState("");
  const debouncedQuery = useDebouncedValue(query, 300);
  const marketQuery = useSkillMarket(
    marketCategory, debouncedQuery, sub === "market",
  );
  const [marketOpen, setMarketOpen] = useState(false);
  const [installing, setInstalling] = useState<string | null>(null);
  const [notice, setNotice] = useState<{
    message: string;
    tone: ToastTone;
  } | null>(null);
  const [viewingId, setViewingId] = useState<string | null>(null);
  const [viewTab, setViewTab] = useState<"preview" | "source">("preview");
  const [displayLocale, setDisplayLocale] = useState<"zh" | "en">("zh");
  const [skillView, setSkillView] = useState<ViewMode>("card");
  const [uninstallTarget, setUninstallTarget] = useState<Skill | null>(null);
  const detailQuery = useCatalogSkill(viewingId);

  function expertItems(): Array<{ skillId: string; enabled: boolean }> {
    return (agentSkillsQuery.data?.items ?? []).map((item) => ({
      skillId: item.skillId,
      enabled: item.enabled,
    }));
  }

  function toggleSkill(skillId: string, enabled: boolean, builtin: boolean, name?: string) {
    setNotice(null);
    if (manageBindings) {
      if (draftBindingsMode) {
        if (!draftBindings.includes(skillId)) {
          setNotice({
            message: "先在卡片上勾选装配，再调整启用状态",
            tone: "warning",
          });
          return;
        }
        setDraftEnabled((current) => ({ ...current, [skillId]: enabled }));
        setNotice({
          message: "已更新草稿，保存装配后生效",
          tone: enabled ? "success" : "warning",
        });
        return;
      }
      const items = expertItems();
      if (!items.some((item) => item.skillId === skillId)) {
        setNotice({
          message: "先装配该技能，再调整启用状态",
          tone: "warning",
        });
        return;
      }
      setAgentSkills.mutate(
        items.map((item) => (
          item.skillId === skillId ? { ...item, enabled } : item
        )),
        {
          onSuccess: () => setNotice({
            message: `${enabled ? "已启用" : "已停用"}${builtin ? "内置技能" : "技能"}${name ? `「${name}」` : ""}`,
            tone: enabled ? "success" : "warning",
          }),
          onError: (cause) => setNotice({
            message: cause instanceof Error ? `操作失败：${cause.message}` : "操作失败",
            tone: "error",
          }),
        },
      );
      return;
    }
    setEnabled.mutate({ skillId, enabled }, {
      onSuccess: () => setNotice({
        message: `${enabled ? "已启用" : "已停用"}${builtin ? "内置技能" : "技能"}${name ? `「${name}」` : ""}`,
        tone: enabled ? "success" : "warning",
      }),
      onError: (cause) => setNotice({
        message: cause instanceof Error ? `操作失败：${cause.message}` : "操作失败",
        tone: "error",
      }),
    });
  }

  function toggleBinding(skillId: string, selected: boolean) {
    if (draftBindingsMode) {
      if (selected) {
        setDraftEnabled((current) => ({
          ...current,
          [skillId]: current[skillId] ?? true,
        }));
      }
      setDraftBindings((current) => (
        selected
          ? [...current, skillId]
          : current.filter((id) => id !== skillId)
      ));
      return;
    }
    if (!selectedExpertId) return;
    const items = expertItems();
    const next = selected
      ? [...items.filter((item) => item.skillId !== skillId),
         { skillId, enabled: true }]
      : items.filter((item) => item.skillId !== skillId);
    setAgentSkills.mutate(next, {
      onError: (cause) => setNotice({
        message: cause instanceof Error ? `操作失败：${cause.message}` : "操作失败",
        tone: "error",
      }),
    });
  }

  async function saveBindings() {
    if (!manageBindings) return;
    try {
      await setAgentSkills.mutateAsync(
        draftBindings.map((skillId) => ({
          skillId,
          enabled: draftEnabled[skillId] ?? true,
        })),
      );
      setNotice({
        message: `已保存技能装配（${draftBindings.length} 个）`,
        tone: "success",
      });
    } catch (cause) {
      setNotice({
        message: cause instanceof Error ? `保存失败：${cause.message}` : "保存失败",
        tone: "error",
      });
    }
  }

  function uninstallSkill(skill: Skill) {
    if (draftBindingsMode) {
      setDraftBindings((current) => current.filter((id) => id !== skill.skillId));
      setUninstallTarget(null);
      return;
    }
    if (selectedExpertId) {
      const next = expertItems()
        .filter((item) => item.skillId !== skill.skillId);
      setAgentSkills.mutate(next, {
        onSuccess: () => {
          setUninstallTarget(null);
          setNotice({ message: `已卸载「${skill.name}」`, tone: "success" });
        },
        onError: (cause) => setNotice({
          message: cause instanceof Error ? `卸载失败：${cause.message}` : "卸载失败",
          tone: "error",
        }),
      });
      return;
    }
    deleteSkill.mutate(
      { packId: skill.packId, skillId: skill.skillId },
      {
        onSuccess: () => {
          setUninstallTarget(null);
          setNotice({ message: `已卸载「${skill.name}」`, tone: "success" });
        },
        onError: (cause) => setNotice({
          message: cause instanceof Error ? `卸载失败：${cause.message}` : "卸载失败",
          tone: "error",
        }),
      },
    );
  }

  const skills = useMemo(() => catalogQuery.data?.items ?? [], [catalogQuery.data]);
  const packs = (packsQuery.data?.items ?? []).filter(
    (pack) => pack.source !== "market" && pack.source !== "expert-install",
  );
  const market = useMemo(() => marketQuery.data?.items ?? [], [marketQuery.data]);
  const needle = query.trim().toLowerCase();
  const boundSkillIds = useMemo(
    () => new Set(
      (agentSkillsQuery.data?.items ?? []).map((item) => item.skillId),
    ),
    [agentSkillsQuery.data],
  );
  const draftBindingSet = useMemo(
    () => new Set(draftBindings),
    [draftBindings],
  );
  const expertEnabled = useMemo(
    () => new Map(
      (agentSkillsQuery.data?.items ?? []).map(
        (item) => [item.skillId, item.enabled] as const,
      ),
    ),
    [agentSkillsQuery.data],
  );
  const displaySkills = useMemo(() => {
    if (!manageBindings) return skills;
    return skills.map((skill) => {
      const saved = expertEnabled.get(skill.skillId);
      const assembled = draftBindingSet.has(skill.skillId);
      const enabled = assembled && skill.skillId in draftEnabled
        ? draftEnabled[skill.skillId]
        : saved ?? skill.enabled !== false;
      return { ...skill, enabled };
    });
  }, [skills, manageBindings, expertEnabled, draftBindingSet, draftEnabled]);
  const installedSkills = useMemo(
    () => displaySkills.filter((skill) => (
      !skill.builtin
      && (draftBindingsMode || boundSkillIds.has(skill.skillId))
    )),
    [displaySkills, boundSkillIds, draftBindingsMode],
  );
  const builtinSkills = useMemo(
    () => displaySkills.filter((skill) => skill.builtin),
    [displaySkills],
  );
  const detailEnabled = detailQuery.data
    ? (manageBindings
        ? (draftBindingsMode && detailQuery.data.skillId in draftEnabled
            ? draftEnabled[detailQuery.data.skillId]
            : expertEnabled.get(detailQuery.data.skillId) ?? true)
        : detailQuery.data.enabled !== false)
    : false;
  const visibleSkills = useMemo(
    () => installedSkills.filter((skill) => (
      !needle
      || `${skill.name} ${skill.description} ${skill.packName}`
        .toLowerCase().includes(needle)
    )),
    [installedSkills, needle],
  );
  const visibleBuiltin = useMemo(
    () => builtinSkills.filter((skill) => (
      !needle
      || `${skill.name} ${skill.description}`
        .toLowerCase().includes(needle)
    )),
    [builtinSkills, needle],
  );
  const visibleMarket = market;

  function skillTable(items: Skill[], builtin: boolean) {
    const columns: Array<Column<Skill>> = [
      {
        key: "name",
        header: "名称",
        render: (skill) => (
          <div className={styles.tableSkill}>
            <SkillIcon name={skillDisplayName(skill)} emoji={skill.emoji} size={24} />
            <b>{skillDisplayName(skill)}</b>
          </div>
        ),
      },
      {
        key: "source",
        header: "来源",
        width: "150px",
        render: (skill) => (builtin ? "内置" : skill.packName || "技能包"),
      },
      {
        key: "description",
        header: "描述",
        render: (skill) => skillDisplayDescription(skill) || "暂无描述",
      },
    ];
    if (draftBindingsMode && !builtin) {
      columns.unshift({
        key: "select",
        header: "",
        width: "42px",
        render: (skill) => (
          <input
            type="checkbox"
            data-testid="agent-skill-check"
            aria-label={skillDisplayName(skill)}
            checked={draftBindingSet.has(skill.skillId)}
            onChange={(event) => setDraftBindings((current) => (
              event.target.checked
                ? [...current, skill.skillId]
                : current.filter((id) => id !== skill.skillId)
            ))}
          />
        ),
      });
    }
    columns.push({
      key: "status",
      header: "状态",
      width: "90px",
      render: (skill) => (
        <StatusTag tone={skill.enabled === false ? "neutral" : "green"}>
          {skill.enabled === false ? "已停用" : "已启用"}
        </StatusTag>
      ),
    });
    columns.push({
      key: "actions",
      header: "",
      width: builtin ? "170px" : "240px",
      render: (skill) => (
        <div className={styles.tableActions}>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setViewingId(skill.skillId);
              setViewTab("preview");
            }}
          >
            查看详情
          </Button>
          <Button
            size="sm"
            variant={skill.enabled === false ? "primary" : "outline"}
            data-testid={`${builtin ? "builtin" : "installed"}-table-toggle-${skill.skillId}`}
            onClick={() => toggleSkill(skill.skillId, skill.enabled === false, builtin, skill.name)}
          >
            {skill.enabled === false ? "启用" : "停用"}
          </Button>
          {builtin ? null : (
            <Button
              size="sm"
              variant="outlineDanger"
              data-testid={`installed-table-delete-${skill.skillId}`}
              onClick={() => setUninstallTarget(skill)}
            >
              卸载
            </Button>
          )}
        </div>
      ),
    });
    return (
      <div
        className={styles.skillTable}
        data-testid={builtin ? "builtin-skill-table" : "installed-skill-table"}
      >
        <Table
          caption={builtin ? "内置技能" : "已安装技能"}
          columns={columns}
          rows={items}
          rowKey={(skill) => skill.skillId}
        />
      </div>
    );
  }

  if (catalogQuery.isLoading || packsQuery.isLoading) {
    return <Loading label="载入技能库…" />;
  }
  if (catalogQuery.isError || packsQuery.isError) {
    return (
      <ErrorState
        message="技能库加载失败"
        onRetry={() => {
          void catalogQuery.refetch();
          void packsQuery.refetch();
        }}
      />
    );
  }

  async function install(entry: SkillMarketEntry, closeDrawer = false) {
    if (!selectedExpertId) {
      setNotice({ message: "请先选择要安装到的专家", tone: "error" });
      return;
    }
    setInstalling(entry.entryId);
    setNotice(null);
    try {
      const pack = await installMutation.mutateAsync({
        entryId: entry.entryId,
        name: entry.name,
        agentId: selectedExpertId ?? undefined,
      });
      setNotice({
        message: `已安装「${pack.name}」（${pack.skillCount} 个技能）`,
        tone: "success",
      });
      setSub("installed");
      if (closeDrawer) setMarketOpen(false);
    } catch (cause) {
      setNotice({
        message: cause instanceof Error ? `安装失败：${cause.message}` : "安装失败",
        tone: "error",
      });
    } finally {
      setInstalling(null);
    }
  }

  function marketCard(entry: SkillMarketEntry, compact = false) {
    return (
      <article
        key={entry.entryId}
        className={`${styles.miniCard} ${styles.marketEntryCard} ${
          compact ? styles.marketImportCard : ""
        }`}
        data-testid="personal-market-card"
      >
        <div className={styles.miniHead}>
          <SkillIcon name={entry.name} emoji={entry.emoji} size={30} />
          <b>{entry.name}</b>
          <span className={styles.spacer} />
          <StatusTag tone={entry.source === "hub" ? "blue" : "neutral"}>
            {entry.source === "hub" ? "SkillHub" : "本地"}
          </StatusTag>
          <StatusTag tone="neutral">{entry.skillCount} 个技能</StatusTag>
        </div>
        <span className={styles.miniMeta}>
          {entry.author} · v{entry.version}
          {entry.downloads > 0 ? ` · ${entry.downloads.toLocaleString()} 次下载` : ""}
        </span>
        <p className={styles.miniDesc}>{entry.description || "暂无描述"}</p>
        {entry.skills.length ? (
          <span className={styles.miniMeta}>包含：{entry.skills.join("、")}</span>
        ) : null}
        <div className={styles.marketCardFoot}>
          <span className={styles.miniMeta}>安装后可在已安装技能中启停/卸载</span>
          <Button
            size="sm"
            data-testid="personal-market-install"
            loading={installing === entry.entryId}
            disabled={!selectedExpertId}
            title={selectedExpertId ? undefined : "请先选择专家"}
            onClick={() => void install(entry, compact)}
          >
            安装
          </Button>
        </div>
      </article>
    );
  }

  return (
    <div className={styles.panel}>
      {!manageBindings && !hideExpertBar ? (
        <div className={styles.skillsExpertBar} data-testid="skills-expert-bar">
          <span className={styles.skillsExpertLabel}>专家</span>
          {agentsQuery.isLoading ? (
            <span className={styles.miniMeta}>载入专家…</span>
          ) : agents.length === 0 ? (
            <span className={styles.miniMeta}>暂无专家，请先在专家页创建</span>
          ) : (
            agents.map((agent) => (
              <button
                key={agent.agentId}
                type="button"
                className={`${styles.skillsExpertChip} ${
                  agent.agentId === selectedExpertId ? styles.skillsExpertChipOn : ""
                }`}
                data-testid={`skills-expert-${agent.agentId}`}
                onClick={() => setSelectedExpertId(agent.agentId)}
              >
                {agent.name}
              </button>
            ))
          )}
        </div>
      ) : null}
      <Tabs
        ariaLabel="技能分区"
        size="lg"
        value={sub}
        onChange={(next) => {
          setSub(next as SkillSub);
          setQuery("");
        }}
        items={SUB_TABS.map(([key, label]) => ({
          key, label, testId: `personal-skills-tab-${key}`,
        }))}
      />
      <Toast
        message={notice?.message ?? null}
        tone={notice?.tone}
        onClose={() => setNotice(null)}
      />

      {sub === "installed" ? (
        <>
          <div className={styles.skillsBar}>
            <input
              className={styles.skillsSearch}
              type="search"
              placeholder="搜索技能"
              aria-label="搜索已安装技能"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            <span>
              {manageBindings
                ? `共 ${installedSkills.length} 个技能 · 已装配 ${draftBindings.length} 个`
                : `共 ${installedSkills.length} 个技能 · 已装配到${
                  selectedExpert ? ` ${selectedExpert.name}` : "未选择专家"
                }`}
            </span>
            <span className={styles.spacer} />
            <ViewToggle
              value={skillView}
              onChange={setSkillView}
              testIdPrefix="installed-view"
            />
            <button
              type="button"
              className={styles.refreshButton}
              aria-label="刷新已安装技能"
              title="刷新"
              data-testid="installed-refresh"
              disabled={catalogQuery.isFetching}
              onClick={() => void catalogQuery.refetch()}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d={icons.refresh} />
              </svg>
            </button>
            {draftBindingsMode ? (
              <Button
                size="sm"
                data-testid="agent-skills-save"
                loading={setAgentSkills.isPending}
                onClick={() => void saveBindings()}
              >
                保存装配
              </Button>
            ) : !embedded ? (
              <Link to="/skills">
                <Button size="sm" variant="outline">管理技能包</Button>
              </Link>
            ) : null}
          </div>
          {visibleSkills.length === 0 ? (
            <Empty
              title={query ? "没有匹配的技能" : "还没有已安装技能"}
              hint="到「技能市场」安装，或到「技能包」创建技能。"
            />
          ) : skillView === "card" ? (
            <div className={styles.skillGrid}>
              {visibleSkills.map((skill) => (
                <SkillCard
                  key={skill.skillId}
                  skill={skill}
                  builtin={false}
                  selectable={manageBindings}
                  deleteLabel={draftBindingsMode ? "移除" : "卸载"}
                  selected={draftBindingsMode
                    ? draftBindingSet.has(skill.skillId)
                    : boundSkillIds.has(skill.skillId)}
                  onSelect={(selected) => toggleBinding(skill.skillId, selected)}
                  onOpen={() => {
                    setViewingId(skill.skillId);
                    setViewTab("preview");
                  }}
                  onToggle={(enabled) => toggleSkill(skill.skillId, enabled, false, skill.name)}
                  onDelete={() => setUninstallTarget(skill)}
                />
              ))}
            </div>
          ) : skillTable(visibleSkills, false)}
        </>
      ) : null}

      {sub === "builtin" ? (
        <>
          <div className={styles.skillsBar}>
            <input
              className={styles.skillsSearch}
              type="search"
              placeholder="搜索内置技能"
              aria-label="搜索内置技能"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            <span>共 {builtinSkills.length} 个内置技能 · 内容只读</span>
            <span className={styles.spacer} />
            <ViewToggle
              value={skillView}
              onChange={setSkillView}
              testIdPrefix="builtin-view"
            />
            <button
              type="button"
              className={styles.refreshButton}
              aria-label="刷新内置技能"
              title="刷新"
              data-testid="builtin-refresh"
              disabled={catalogQuery.isFetching}
              onClick={() => void catalogQuery.refetch()}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d={icons.refresh} />
              </svg>
            </button>
          </div>
          {visibleBuiltin.length === 0 ? (
            <Empty
              title={query ? "没有匹配的内置技能" : "没有可用内置技能"}
              hint="内置技能随运行时发行，不需要安装。"
            />
          ) : skillView === "card" ? (
            <div className={styles.skillGrid}>
              {visibleBuiltin.map((skill) => (
                <SkillCard
                  key={skill.skillId}
                  skill={skill}
                  builtin
                  onOpen={() => {
                    setViewingId(skill.skillId);
                    setViewTab("preview");
                  }}
                  onToggle={(enabled) => toggleSkill(skill.skillId, enabled, true, skill.name)}
                />
              ))}
            </div>
          ) : skillTable(visibleBuiltin, true)}
        </>
      ) : null}

      {sub === "market" ? (
        <>
          <div className={styles.skillsBar}>
            <input
              className={`${styles.skillsSearch} ${styles.skillsSearchMain}`}
              type="search"
              placeholder="搜索技能名称、描述或分类…"
              aria-label="搜索技能市场"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
            <Button
              variant="outline"
              loading={marketQuery.isFetching}
              onClick={() => void marketQuery.refetch()}
            >
              刷新
            </Button>
          </div>
          <div className={styles.marketCategories} data-testid="personal-market-categories">
            <span
              className={styles.marketIndicator}
              aria-hidden="true"
              style={{ transform: `translateX(${categoryIndex * 100}%)` }}
            />
            {MARKET_CATEGORIES.map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={marketCategory === key ? styles.marketCategoryOn : undefined}
                data-testid={`personal-market-category-${key}`}
                onClick={() => setMarketCategory(key)}
              >
                {label}
              </button>
            ))}
          </div>
          {marketQuery.isLoading ? (
            <Loading label="正在连接 SkillHub…" />
          ) : marketQuery.isError ? (
            <ErrorState
              message="SkillHub 技能市场加载失败"
              onRetry={() => void marketQuery.refetch()}
            />
          ) : visibleMarket.length === 0 ? (
            <Empty
              title={query ? "没有匹配的技能" : "SkillHub 暂无可展示条目"}
              hint={query ? "换个关键词试试。" : "稍后重试或检查 SkillHub 连接。"}
            />
          ) : (
            <div className={styles.marketEntryGrid}>
              {visibleMarket.map((entry) => marketCard(entry))}
            </div>
          )}
        </>
      ) : null}

      {sub === "packs" ? (
        <>
          <div className={styles.skillsBar}>
            <span>共 {packs.length} 个技能包</span>
            <span className={styles.spacer} />
            {!embedded ? (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="personal-skills-market-open"
                  onClick={() => setMarketOpen(true)}
                >
                  技能市场
                </Button>
                <Link to="/skills">
                  <Button size="sm" variant="outline">打开技能库</Button>
                </Link>
              </>
            ) : null}
          </div>
          {packs.length === 0 ? (
            <Empty
              title="还没有技能包"
              hint="从技能市场安装，或到技能库创建。"
            />
          ) : (
            <div className={styles.cards}>
              {packs.map((pack) => (
                <Link
                  key={pack.packId}
                  to="/skills"
                  className={styles.miniCard}
                  data-testid="personalization-skill-pack"
                >
                  <div className={styles.miniHead}>
                    <b>{pack.name}</b>
                    <StatusTag tone="neutral">{pack.skillCount} 个技能</StatusTag>
                  </div>
                  <span className={styles.miniMeta}>
                    {pack.shared ? "已共享" : "私有"} · {pack.ownerName || "—"}
                  </span>
                  <p className={styles.miniDesc}>{pack.description || "暂无描述"}</p>
                </Link>
              ))}
            </div>
          )}
        </>
      ) : null}

      <Drawer
        open={viewingId !== null}
        onOpenChange={(open) => {
          if (!open) setViewingId(null);
        }}
        title="查看技能"
        width={720}
        footer={(
          <>
            {detailQuery.data && !detailQuery.data.builtin && !embedded ? (
              <Link to="/skills">
                <Button size="sm" variant="outline">打开技能库</Button>
              </Link>
            ) : null}
            <span className={styles.spacer} />
            <Button
              size="sm"
              variant="secondary"
              data-testid="skill-detail-close"
              onClick={() => setViewingId(null)}
            >
              关闭
            </Button>
          </>
        )}
      >
        {detailQuery.isLoading ? (
          <Loading label="读取技能…" />
        ) : detailQuery.isError ? (
          <ErrorState
            message="技能详情加载失败"
            onRetry={() => void detailQuery.refetch()}
          />
        ) : detailQuery.data ? (
          <div className={styles.skillDetail}>
            <div className={styles.skillFieldGrid}>
              <ReadonlyField
                label="名称"
                value={detailQuery.data.name}
                testId="skill-detail-name"
              />
              <ReadonlyField
                label="Emoji"
                value={detailQuery.data.emoji}
                testId="skill-detail-emoji"
              />
              <ReadonlyField
                label="来源"
                value={detailQuery.data.builtin
                  ? "内置"
                  : `技能包 · ${detailQuery.data.packName}`}
                action={(
                  <span className={styles.skillSourceToggle}>
                    <span>
                      {detailEnabled ? "已启用" : "已停用"}
                    </span>
                    <Switch
                      checked={detailEnabled}
                      label="启用技能"
                      testId="skill-detail-toggle"
                      onChange={(next) =>
                        toggleSkill(
                          detailQuery.data!.skillId, next,
                          Boolean(detailQuery.data!.builtin),
                          detailQuery.data!.name,
                        )}
                    />
                  </span>
                )}
              />
              <ReadonlyField
                label="路径"
                value={detailQuery.data.path}
                testId="skill-detail-path"
                mono
              />
            </div>
            <ReadonlyField
              label="描述"
              value={detailQuery.data.description || "暂无描述"}
              testId="skill-detail-description"
              multiline
            />
            <section className={styles.skillDisplayBox}>
              <div className={styles.skillDisplayHead}>
                <div>
                  <b>界面展示</b>
                  <span>按界面语言分别填写；未填时回退到技能名称与描述。</span>
                </div>
                <Tabs
                  ariaLabel="界面展示语言"
                  variant="segmented"
                  value={displayLocale}
                  onChange={(next) => setDisplayLocale(next as "zh" | "en")}
                  items={[
                    { key: "zh", label: "中文", testId: "skill-display-zh" },
                    { key: "en", label: "English", testId: "skill-display-en" },
                  ]}
                />
              </div>
              <div className={styles.skillDisplayFields}>
                <ReadonlyField
                  label="展示名称"
                  value={
                    detailQuery.data.display?.[displayLocale]?.name?.trim()
                    || detailQuery.data.name
                  }
                  testId="skill-detail-display-name"
                />
                <ReadonlyField
                  label="简短描述"
                  value={
                    detailQuery.data.display?.[displayLocale]?.description?.trim()
                    || detailQuery.data.description
                    || "暂无描述"
                  }
                  testId="skill-detail-display-description"
                  multiline
                />
              </div>
            </section>
            <div className={styles.skillContentBar}>
              <b>技能实现内容</b>
              <span className={styles.spacer} />
              <Tabs
                ariaLabel="技能详情视图"
                variant="segmented"
                value={viewTab}
                onChange={(next) => setViewTab(next as "preview" | "source")}
                items={[
                  { key: "preview", label: "预览" },
                  { key: "source", label: "源码" },
                ]}
              />
            </div>
            {viewTab === "preview" ? (
              <div className={styles.skillDetailPreview} data-testid="skill-detail-preview">
                <MarkdownView content={detailQuery.data.content ?? ""} />
              </div>
            ) : (
              <pre className={styles.skillDetailSource} data-testid="skill-detail-source">
                {detailQuery.data.content ?? ""}
              </pre>
            )}
          </div>
        ) : null}
      </Drawer>

      <Drawer
        open={marketOpen}
        onOpenChange={setMarketOpen}
        title="从技能市场导入"
        description="将本地技能目录中的条目添加为新技能包。"
        width={520}
      >
        {marketQuery.isLoading ? (
          <Loading label="读取技能市场…" />
        ) : marketQuery.isError ? (
          <ErrorState
            message="技能市场加载失败"
            onRetry={() => void marketQuery.refetch()}
          />
        ) : market.length === 0 ? (
          <Empty title="还没有配置本地技能目录" />
        ) : (
          <div className={styles.marketImportList}>
            {market.map((entry) => marketCard(entry, true))}
          </div>
        )}
      </Drawer>

      <Dialog
        open={uninstallTarget !== null}
        onOpenChange={(open) => {
          if (!open) setUninstallTarget(null);
        }}
        title={draftBindingsMode ? "从装配中移除" : "卸载技能"}
        description={uninstallTarget
          ? draftBindingsMode
            ? `从专家「${selectedExpert?.name ?? ""}」的装配中移除「${uninstallTarget.name}」，保存后生效。`
            : selectedExpert
              ? `从专家「${selectedExpert.name}」卸载「${uninstallTarget.name}」。`
              : `从「${uninstallTarget.packName}」中移除「${uninstallTarget.name}」。`
          : undefined}
        width={420}
        align="top"
        footer={(
          <>
            <Button
              variant="secondary"
              onClick={() => setUninstallTarget(null)}
            >
              取消
            </Button>
            <Button
              variant="danger"
              loading={deleteSkill.isPending}
              data-testid="installed-uninstall-confirm"
              onClick={() => {
                if (uninstallTarget) uninstallSkill(uninstallTarget);
              }}
            >
              {draftBindingsMode ? "移除" : "卸载"}
            </Button>
          </>
        )}
      >
        <p>
          {draftBindingsMode
            ? "只从当前专家的装配中移除，保存装配后生效。"
            : selectedExpert
              ? "只会从当前专家移除该技能，其他专家的装配不受影响。"
              : "卸载后该技能会从技能包中删除；已装配它的专家需要重新发布后才会生效。"}
        </p>
      </Dialog>
    </div>
  );
}
