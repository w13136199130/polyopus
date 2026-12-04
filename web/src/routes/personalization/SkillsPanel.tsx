/** 个性化 · 技能：已安装 / 内置 / 市场 / 技能包（Octop 式子页）。 */

import { useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router";
import {
  Button, Drawer, Empty, ErrorState, Loading, StatusTag, Switch, Table, Tabs,
  Toast, ViewToggle, type Column, type ToastTone, type ViewMode,
} from "@/components/ui";
import type { Skill, SkillMarketEntry } from "@/lib/api/wire";
import {
  useCatalogSkill,
  useInstallMarketEntry,
  useSetCatalogSkillEnabled,
  useSkillCatalog,
  useSkillMarket,
  useSkillPacks,
} from "@/features/skills/api";
import { MarkdownView } from "@/components/markdown/MarkdownView";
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
  skill, builtin, onOpen, onToggle,
}: {
  skill: Skill;
  builtin: boolean;
  onOpen: () => void;
  onToggle: (enabled: boolean) => void;
}) {
  const enabled = skill.enabled !== false;
  return (
    <article
      className={`${styles.skillCard} ${builtin && !enabled ? styles.builtinOff : ""}`}
      data-testid={builtin ? "builtin-skill-card" : "installed-skill-card"}
      role="button"
      tabIndex={0}
      onClick={onOpen}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") onOpen();
      }}
    >
      <div className={styles.skillCardHead}>
        <SkillIcon name={skillDisplayName(skill)} emoji={skill.emoji} size={38} />
        <div className={styles.skillCardTitle}>
          <b>{skillDisplayName(skill)}</b>
          <div className={styles.skillCardTags}>
            <StatusTag tone="neutral">{builtin ? "内置" : "技能包"}</StatusTag>
            {builtin ? (
              <StatusTag tone={enabled ? "green" : "neutral"}>
                {enabled ? "已启用" : "已停用"}
              </StatusTag>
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
        {builtin ? (
          <Button
            size="sm"
            variant={enabled ? "outline" : "primary"}
            data-testid={`builtin-toggle-${skill.skillId}`}
            onClick={(event) => {
              event.stopPropagation();
              onToggle(!enabled);
            }}
          >
            {enabled ? "停用" : "启用"}
          </Button>
        ) : (
          <span className={styles.skillCardSource}>{skill.packName}</span>
        )}
      </div>
    </article>
  );
}

export function SkillsPanel() {
  const catalogQuery = useSkillCatalog();
  const packsQuery = useSkillPacks();
  const marketQuery = useSkillMarket();
  const installMutation = useInstallMarketEntry();
  const setEnabled = useSetCatalogSkillEnabled();
  const [sub, setSub] = useState<SkillSub>("installed");
  const [marketCategory, setMarketCategory] =
    useState<MarketCategory>("recommended");
  const categoryIndex = MARKET_CATEGORIES.findIndex(
    ([key]) => key === marketCategory,
  );
  const [query, setQuery] = useState("");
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
  const detailQuery = useCatalogSkill(viewingId);

  function toggleBuiltin(skillId: string, enabled: boolean) {
    setNotice(null);
    setEnabled.mutate({ skillId, enabled }, {
      onSuccess: () => setNotice({
        message: enabled ? "已启用内置技能" : "已停用内置技能",
        tone: enabled ? "success" : "warning",
      }),
      onError: (cause) => setNotice({
        message: cause instanceof Error ? `操作失败：${cause.message}` : "操作失败",
        tone: "error",
      }),
    });
  }

  const skills = useMemo(() => catalogQuery.data?.items ?? [], [catalogQuery.data]);
  const packs = packsQuery.data?.items ?? [];
  const market = useMemo(() => marketQuery.data?.items ?? [], [marketQuery.data]);
  const needle = query.trim().toLowerCase();
  const installedSkills = useMemo(
    () => skills.filter((skill) => !skill.builtin),
    [skills],
  );
  const builtinSkills = useMemo(
    () => skills.filter((skill) => skill.builtin),
    [skills],
  );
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
  const visibleMarket = useMemo(() => {
    const searched = market.filter((entry) => (
      !needle
      || `${entry.name} ${entry.description} ${entry.tags.join(" ")}`
        .toLowerCase().includes(needle)
    ));
    if (marketCategory === "trending") {
      return searched.filter((entry) => entry.trending);
    }
    if (marketCategory === "downloads") {
      return searched.filter((entry) => entry.downloads > 0)
        .sort((left, right) => right.downloads - left.downloads);
    }
    if (marketCategory === "newest") {
      return [...searched].sort((left, right) =>
        right.publishedAt.localeCompare(left.publishedAt));
    }
    return searched.filter((entry) => entry.featured);
  }, [market, needle, marketCategory]);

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
    if (builtin) {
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
    }
    columns.push({
      key: "actions",
      header: "",
      width: "170px",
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
          {builtin ? (
            <Button
              size="sm"
              variant={skill.enabled === false ? "primary" : "outline"}
              data-testid={`builtin-table-toggle-${skill.skillId}`}
              onClick={() => toggleBuiltin(skill.skillId, skill.enabled === false)}
            >
              {skill.enabled === false ? "启用" : "停用"}
            </Button>
          ) : null}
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
    setInstalling(entry.entryId);
    setNotice(null);
    try {
      const pack = await installMutation.mutateAsync(entry.entryId);
      setNotice({
        message: `已安装「${pack.name}」（${pack.skillCount} 个技能）`,
        tone: "success",
      });
      setSub("packs");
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
        className={`${styles.miniCard} ${compact ? styles.marketImportCard : ""}`}
        data-testid="personal-market-card"
      >
        <div className={styles.miniHead}>
          <SkillIcon name={entry.name} emoji={entry.emoji} size={30} />
          <b>{entry.name}</b>
          <span className={styles.spacer} />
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
          <span className={styles.miniMeta}>安装为新技能包</span>
          <Button
            size="sm"
            data-testid="personal-market-install"
            loading={installing === entry.entryId}
            onClick={() => void install(entry, compact)}
          >
            添加为技能包
          </Button>
        </div>
      </article>
    );
  }

  return (
    <div className={styles.panel}>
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
            <span>共 {installedSkills.length} 个技能 · 来自你的技能包</span>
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
            <Link to="/skills">
              <Button size="sm" variant="outline">管理技能包</Button>
            </Link>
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
                  onOpen={() => {
                    setViewingId(skill.skillId);
                    setViewTab("preview");
                  }}
                  onToggle={() => undefined}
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
                  onToggle={(enabled) => toggleBuiltin(skill.skillId, enabled)}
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
          {marketQuery.isError ? (
            <ErrorState
              message="技能市场加载失败"
              onRetry={() => void marketQuery.refetch()}
            />
          ) : visibleMarket.length === 0 ? (
            <Empty
              title={query
                ? "没有匹配的技能包"
                : marketCategory === "trending"
                  ? "暂无近期飙升条目"
                  : marketCategory === "downloads"
                    ? "本地目录未提供下载量"
                    : marketCategory === "newest"
                      ? "暂无上新记录"
                      : "还没有配置本地技能目录"}
              hint={query
                ? "换个关键词试试。"
                : "本地目录可在 index.json 中提供 featured/trending/downloads/publishedAt。"}
            />
          ) : (
            <div className={styles.cards}>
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
            {detailQuery.data && !detailQuery.data.builtin ? (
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
                action={detailQuery.data.builtin ? (
                  <span className={styles.skillSourceToggle}>
                    <span>
                      {detailQuery.data.enabled === false ? "已停用" : "已启用"}
                    </span>
                    <Switch
                      checked={detailQuery.data.enabled !== false}
                      label="启用内置技能"
                      testId="skill-detail-toggle"
                      onChange={(next) =>
                        toggleBuiltin(detailQuery.data!.skillId, next)}
                    />
                  </span>
                ) : undefined}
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
    </div>
  );
}
