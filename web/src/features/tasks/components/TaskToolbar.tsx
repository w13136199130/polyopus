import { useEffect, useRef, useState } from "react";
import { Button, Chip } from "@/components/ui";
import type { SourceView, TicketRow } from "@/lib/api/wire";
import { useT, type MessageKey } from "@/lib/i18n";
import styles from "./TaskToolbar.module.css";

export type TaskSort = "newest" | "oldest" | "cost";

const SORT_LABEL: Record<TaskSort, MessageKey> = {
  newest: "tasks.sort.newest",
  oldest: "tasks.sort.oldest",
  cost: "tasks.sort.cost",
};

export interface TaskToolbarProps {
  rows: readonly TicketRow[];
  filteredCount: number;
  sources: readonly SourceView[];
  sourceId: string;
  executor: string;
  scheduleOnly: boolean;
  query: string;
  sort: TaskSort;
  hasFilters: boolean;
  onParam: (key: string, value: string | null) => void;
  onClear: () => void;
}

function SearchIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.4" />
      <path d="m10.5 10.5 3 3" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

function FilterIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M2.5 4h11M4.5 8h7M6.5 12h3"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg width="11" height="11" viewBox="0 0 12 12" fill="none" aria-hidden="true">
      <path
        d="m3 3 6 6M9 3 3 9"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
    </svg>
  );
}

/**
 * 任务工具条 (docs/52 §8): 主行负责结果统计、搜索、排序与筛选入口；
 * 来源/执行器收进可展开的筛选面板，避免长来源名撑成多排胶囊墙。
 */
export function TaskToolbar({
  rows,
  filteredCount,
  sources,
  sourceId,
  executor,
  scheduleOnly,
  query,
  sort,
  hasFilters,
  onParam,
  onClear,
}: TaskToolbarProps) {
  const tr = useT();
  const [filtersOpen, setFiltersOpen] = useState(hasFilters);
  const [searchValue, setSearchValue] = useState(query);
  const composingRef = useRef(false);

  useEffect(() => {
    if (!composingRef.current) setSearchValue(query);
  }, [query]);

  const executors = Array.from(
    new Set(rows.map((row) => row.executor || "builtin")),
  );
  const manualCount = rows.filter((row) => !row.sourceId).length;
  const sourceCount = (id: string) => rows.filter((row) => row.sourceId === id).length;
  const executorCount = (value: string) =>
    rows.filter((row) => (row.executor || "builtin") === value).length;

  const sourceLabel =
    sourceId === "__manual"
      ? tr("tasks.manual")
      : (sources.find((source) => source.sourceId === sourceId)?.name ?? sourceId);
  const executorLabel = executor === "builtin" ? tr("tasks.builtinShort") : executor;
  const activeFilterCount = (sourceId ? 1 : 0) + (executor ? 1 : 0) + (scheduleOnly ? 1 : 0);

  function clearAll() {
    onClear();
    setFiltersOpen(false);
  }

  return (
    <div className={styles.toolbar} data-testid="task-filters">
      <div className={styles.topRow}>
        <div className={styles.summary}>
          <span className={styles.count}>{tr("tasks.count", { count: filteredCount })}</span>
          {activeFilterCount > 0 ? (
            <div className={styles.activeFilters} aria-label={tr("tasks.activeFiltersAria")}>
              {sourceId ? (
                <button
                  type="button"
                  className={styles.token}
                  data-testid="task-filter-source-token"
                  title={tr("tasks.removeSourceFilter", { label: sourceLabel })}
                  onClick={() => onParam("source", null)}
                >
                  <span className={styles.tokenLabel}>{tr("tasks.source")}</span>
                  <span className={styles.tokenValue}>{sourceLabel}</span>
                  <CloseIcon />
                </button>
              ) : null}
              {executor ? (
                <button
                  type="button"
                  className={styles.token}
                  data-testid="task-filter-executor-token"
                  title={tr("tasks.removeExecutorFilter", { label: executorLabel })}
                  onClick={() => onParam("executor", null)}
                >
                  <span className={styles.tokenLabel}>{tr("page.tasks.executor")}</span>
                  <span className={styles.tokenValue}>{executorLabel}</span>
                  <CloseIcon />
                </button>
              ) : null}
              {scheduleOnly ? (
                <button
                  type="button"
                  className={styles.token}
                  data-testid="task-filter-schedule-token"
                  title={tr("tasks.removeScheduleFilter")}
                  onClick={() => onParam("kind", null)}
                >
                  <span className={styles.tokenValue}>{tr("tasks.scheduleOnly")}</span>
                  <CloseIcon />
                </button>
              ) : null}
            </div>
          ) : null}
        </div>

        <div className={styles.controls}>
          <label className={styles.searchBox}>
            <SearchIcon />
            <input
              className={styles.search}
              type="text"
              inputMode="search"
              aria-label={tr("tasks.searchAria")}
              data-testid="task-search"
              placeholder={tr("tasks.searchPlaceholder")}
              value={searchValue}
              onChange={(event) => {
                const value = event.target.value;
                setSearchValue(value);
                if (!composingRef.current) onParam("q", value || null);
              }}
              onCompositionStart={() => {
                composingRef.current = true;
              }}
              onCompositionEnd={(event) => {
                composingRef.current = false;
                const value = event.currentTarget.value;
                setSearchValue(value);
                onParam("q", value || null);
              }}
            />
            {searchValue ? (
              <button
                type="button"
                className={styles.clearSearch}
                aria-label={tr("tasks.clearSearchAria")}
                onClick={() => {
                  setSearchValue("");
                  onParam("q", null);
                }}
              >
                ×
              </button>
            ) : null}
          </label>
          <select
            className={styles.sort}
            aria-label={tr("tasks.sortAria")}
            data-testid="task-sort"
            value={sort}
            onChange={(event) =>
              onParam("sort", event.target.value === "newest" ? null : event.target.value)}
          >
            {(Object.keys(SORT_LABEL) as TaskSort[]).map((key) => (
              <option key={key} value={key}>{tr(SORT_LABEL[key])}</option>
            ))}
          </select>
          <Button
            size="sm"
            variant="outline"
            aria-expanded={filtersOpen}
            aria-controls="task-filter-panel"
            data-testid="task-filter-toggle"
            onClick={() => setFiltersOpen((open) => !open)}
          >
            <FilterIcon />
            {tr("tasks.filter")}
            {activeFilterCount > 0 ? (
              <span className={styles.filterBadge}>{activeFilterCount}</span>
            ) : null}
          </Button>
          {hasFilters ? (
            <Button
              size="sm"
              variant="ghost"
              data-testid="task-clear-filters"
              onClick={clearAll}
            >
              {tr("tasks.clearFilters")}
            </Button>
          ) : null}
        </div>
      </div>

      {filtersOpen ? (
        <div id="task-filter-panel" className={styles.filterPanel}>
          <section className={styles.filterGroup}>
            <div className={styles.groupHeader}>
              <span className={styles.groupTitle}>{tr("tasks.source")}</span>
              <span className={styles.groupHint}>{tr("tasks.filterSourceHint")}</span>
            </div>
            <div className={styles.chipRow}>
              <Chip active={!sourceId} onClick={() => onParam("source", null)} count={rows.length}>
                {tr("tasks.all")}
              </Chip>
              {manualCount > 0 ? (
                <Chip
                  active={sourceId === "__manual"}
                  onClick={() => onParam("source", "__manual")}
                  count={manualCount}
                >
                  {tr("tasks.manual")}
                </Chip>
              ) : null}
              {sources.map((source) => (
                <Chip
                  key={source.sourceId}
                  className={styles.sourceChip}
                  active={sourceId === source.sourceId}
                  onClick={() => onParam("source", source.sourceId)}
                  count={sourceCount(source.sourceId)}
                  testId="task-source"
                  title={source.name}
                >
                  {source.name}
                </Chip>
              ))}
            </div>
          </section>

          <section className={styles.filterGroup}>
            <div className={styles.groupHeader}>
              <span className={styles.groupTitle}>{tr("page.tasks.executor")}</span>
              <label className={styles.scheduleOnly}>
                <input
                  type="checkbox"
                  checked={scheduleOnly}
                  onChange={(event) =>
                    onParam("kind", event.target.checked ? "schedule" : null)}
                />
                {tr("tasks.scheduleOnly")}
              </label>
            </div>
            <div className={styles.chipRow}>
              <Chip active={!executor} onClick={() => onParam("executor", null)} count={rows.length}>
                {tr("tasks.all")}
              </Chip>
              {executors.map((value) => (
                <Chip
                  key={value}
                  active={executor === value}
                  onClick={() => onParam("executor", value)}
                  count={executorCount(value)}
                >
                  {value === "builtin" ? tr("tasks.builtinShort") : value}
                </Chip>
              ))}
            </div>
          </section>
        </div>
      ) : null}
    </div>
  );
}
