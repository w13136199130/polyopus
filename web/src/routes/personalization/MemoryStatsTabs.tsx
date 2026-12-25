import { Button, Chip, Empty, ErrorState, Loading, StatusTag } from "@/components/ui";
import { useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import type {
  MemoryAtom, MemoryKind, MemoryRetrievalInfo, MemorySearchResult,
  MemoryStatus, MemoryTopic,
} from "@/lib/api/wire";
import type {
  useMemorySummary, useMemories, useMemoryTopics, useRebuildTopics,
  useResolveConflict, useUpdateMemory,
} from "@/features/memory/api";
import {
  memoryKindLabel, memoryStatusLabel, useSearchMemories,
} from "@/features/memory/api";
import { usePersonalizationMemoryT } from "@/lib/personalizationMemoryI18n";
import icons from "@/layouts/icons";
import styles from "./MemoryPanel.module.css";
import pageStyles from "./PersonalizationPage.module.css";
import {
  KIND_COLORS, KINDS, SEDIMENT_STATUSES, STATUSES, MemoryWhyBox, dayLabel,
  formatTime, statusTone,
} from "./MemoryPanelShared";
import type { Tab } from "./MemoryPanelShared";

export function MemoryOverviewTab({
  paused, setTab, summaryQuery, refresh, setCreating, activeCount,
  newLast7Days, keyTopics, byKind, pendingCount, totalCount, recent, growth,
  gradient, kindTotal, retrieval,
}: {
  paused: boolean;
  setTab: Dispatch<SetStateAction<Tab>>;
  summaryQuery: ReturnType<typeof useMemorySummary>;
  refresh: () => void;
  setCreating: Dispatch<SetStateAction<boolean>>;
  activeCount: number;
  newLast7Days: number;
  keyTopics: number;
  byKind: Record<string, number | undefined>;
  pendingCount: number;
  totalCount: number;
  recent: MemoryAtom[];
  growth: Array<{ date: string; count: number }>;
  gradient: string;
  kindTotal: number;
  retrieval?: MemoryRetrievalInfo;
}) {
  const ct = usePersonalizationMemoryT();
  return (
    <>
      <>
        <section className={styles.hero}>
          <span className={styles.heroIcon}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons.cpu} />
            </svg>
          </span>
          <div className={styles.heroText}>
            <h2>
              {ct("记忆概览")}
              <span
                className={`${styles.runState} ${
                  paused ? styles.runPaused : ""
                }`}
              >
                {paused ? ct("● 已暂停写入") : ct("● 记忆运行中")}
              </span>
            </h2>
            <p>{ct("快速了解当前专家记住了什么，以及记忆处理是否正常。")}</p>
          </div>
          <div className={styles.heroActions}>
            <Button size="sm" variant="outline" onClick={() => setTab("settings")}>
              {ct("设置")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              loading={summaryQuery.isFetching}
              onClick={refresh}
            >
              {ct("刷新")}
            </Button>
            <Button size="sm" data-testid="memory-new" onClick={() => setCreating(true)}>
              {ct("＋ 新增记忆")}
            </Button>
          </div>
        </section>

        {retrieval ? (
          <div className={styles.retrievalNotice} data-testid="memory-retrieval-mode">
            <b>{ct("召回方式：{label}", { label: ct(retrieval.label) })}</b>
            <span>
              {ct("{description}；{scoring}", {
                description: retrieval.description,
                scoring: retrieval.scoring,
              })}
            </span>
          </div>
        ) : null}

        <div className={styles.stats}>
          <article className={styles.stat} data-testid="memory-stat-active">
            <span className={styles.statIcon} style={{ color: "#722ED1" }}>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.database} /></svg>
            </span>
            <div className={styles.statBody}>
              <small>{ct("长期记忆")}</small>
              <b>{activeCount}</b>
            </div>
            {newLast7Days > 0 ? (
              <em className={styles.statDelta}>
                {ct("+{n} / 7天", { n: newLast7Days })}
              </em>
            ) : null}
          </article>
          <article className={styles.stat}>
            <span className={styles.statIcon} style={{ color: "#8B5CF6" }}>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.spark} /></svg>
            </span>
            <div className={styles.statBody}>
              <small>{ct("关键类型")}</small>
              <b>{keyTopics}</b>
            </div>
          </article>
          <article className={styles.stat}>
            <span className={styles.statIcon} style={{ color: "#3B82F6" }}>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.chat} /></svg>
            </span>
            <div className={styles.statBody}>
              <small>{ct("对话记忆")}</small>
              <b>{byKind.episode ?? 0}</b>
            </div>
          </article>
          <article className={styles.stat} data-testid="memory-stat-pending">
            <span className={styles.statIcon} style={{ color: "#F59E0B" }}>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.clock} /></svg>
            </span>
            <div className={styles.statBody}>
              <small>{ct("待沉淀")}</small>
              <b>{pendingCount}</b>
            </div>
          </article>
        </div>

        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>{ct("记忆流水线")}</h3>
            <span className={styles.cardHint}>
              {ct("对话记忆在会话结束后自动提取；确认后进入长期记忆。")}
            </span>
          </div>
          <div className={styles.pipeline}>
            <div><b>{totalCount}</b><span>{ct("全部记忆")}</span></div>
            <i className={styles.pipeArrow}>→</i>
            <div><b>{pendingCount}</b><span>{ct("待沉淀")}</span></div>
            <i className={styles.pipeArrow}>→</i>
            <div><b>{activeCount}</b><span>{ct("已沉淀")}</span></div>
            <div className={styles.pipelineMeta}>
              {ct("近 7 天新增 {n} 条 · 最近更新 {time}", {
                n: newLast7Days,
                time: recent[0]
                  ? formatTime(recent[0].updatedAt)
                  : ct("暂无"),
              })}
            </div>
          </div>
        </section>

        <div className={styles.charts}>
          <section className={styles.card}>
            <div className={styles.cardHead}>
              <h3>{ct("近 7 天记忆增长")}</h3>
              <span className={styles.cardHint}>{ct("按创建时间统计")}</span>
            </div>
            <div className={styles.bars}>
              {growth.map((day) => {
                const max = Math.max(1, ...growth.map((item) => item.count));
                const height = day.count
                  ? Math.max(10, (day.count / max) * 100)
                  : 0;
                return (
                  <div key={day.date} className={styles.barCol}>
                    <span className={styles.barValue}>{day.count || ""}</span>
                    <i className={styles.bar} style={{ height: `${height}%` }} />
                    <small>{dayLabel(day.date)}</small>
                  </div>
                );
              })}
            </div>
          </section>

          <section className={styles.card}>
            <div className={styles.cardHead}>
              <h3>{ct("记忆类型")}</h3>
              <span className={styles.cardHint}>{ct("全部记忆")}</span>
            </div>
            <div className={styles.donutRow}>
              <div
                className={styles.donut}
                style={{ background: gradient }}
                data-testid="memory-donut"
              >
                <span><b>{kindTotal}</b><small>{ct("条记忆")}</small></span>
              </div>
              <div className={styles.legend}>
                {KINDS.map((value) => (
                  <div key={value}>
                    <i style={{ background: KIND_COLORS[value] }} />
                    <span>{memoryKindLabel(value)}</span>
                    <b>{byKind[value] ?? 0}</b>
                  </div>
                ))}
              </div>
            </div>
          </section>
        </div>

        {recent.length ? (
          <section className={styles.card}>
            <div className={styles.cardHead}>
              <h3>{ct("最近更新")}</h3>
              <span className={styles.cardHint}>{ct("来自当前作用域")}</span>
            </div>
            <div className={styles.recentList}>
              {recent.slice(0, 4).map((item) => (
                <div key={item.id} className={styles.recentRow}>
                  <StatusTag tone={statusTone(item.status)}>
                    {memoryStatusLabel(item.status)}
                  </StatusTag>
                  <span className={styles.recentKind}>{memoryKindLabel(item.kind)}</span>
                  <p>{item.text}</p>
                  <time>{formatTime(item.updatedAt)}</time>
                </div>
              ))}
            </div>
          </section>
        ) : null}
      </>
    </>
  );
}

export function MemorySedimentTab({
  sedimentStatus, setSedimentStatus, sedimentKind, setSedimentKind,
  memoriesQuery, sedimentItems, setCreating, items, resolveConflict,
  updateMemory, review, setNotice, setError,
}: {
  sedimentStatus: "all" | "active" | "pending_review" | "retired";
  setSedimentStatus: Dispatch<SetStateAction<"all" | "active" | "pending_review" | "retired">>;
  sedimentKind: "all" | MemoryKind;
  setSedimentKind: Dispatch<SetStateAction<"all" | MemoryKind>>;
  memoriesQuery: ReturnType<typeof useMemories>;
  sedimentItems: MemoryAtom[];
  setCreating: Dispatch<SetStateAction<boolean>>;
  items: MemoryAtom[];
  resolveConflict: ReturnType<typeof useResolveConflict>;
  updateMemory: ReturnType<typeof useUpdateMemory>;
  review: (item: MemoryAtom, next: "active" | "retired", message: string) => void;
  setNotice: Dispatch<SetStateAction<string | null>>;
  setError: Dispatch<SetStateAction<string | null>>;
}) {
  const ct = usePersonalizationMemoryT();
  return (
    <>
      <section className={styles.card}>
        <div className={styles.cardHead}>
          <h3>{ct("记忆沉淀")}</h3>
          <span className={styles.cardHint}>
            {ct("审阅提取出的记忆；采纳后进入长期记忆，忽略后退休。")}
          </span>
        </div>
        <div className={styles.filters}>
          <div className={styles.chips}>
            {SEDIMENT_STATUSES.map(([key, label]) => (
              <Chip
                key={key}
                active={sedimentStatus === key}
                onClick={() => setSedimentStatus(key)}
              >
                {ct(label)}
              </Chip>
            ))}
          </div>
          <select
            className={styles.select}
            aria-label={ct("沉淀类型")}
            value={sedimentKind}
            onChange={(event) => setSedimentKind(
              event.target.value as "all" | MemoryKind,
            )}
          >
            <option value="all">{ct("全部类型")}</option>
            {KINDS.map((value) => (
              <option key={value} value={value}>{memoryKindLabel(value)}</option>
            ))}
          </select>
        </div>
        {memoriesQuery.isLoading ? <Loading label={ct("载入记忆沉淀…")} /> : (
          sedimentItems.length === 0 ? (
            <Empty
              title={ct("没有符合条件的记忆")}
              hint={ct("对话结束后会自动提取候选；也可以手动新增一条。")}
              action={{ label: ct("新增记忆"), onClick: () => setCreating(true) }}
            />
          ) : (
            <div className={styles.stack}>
              {sedimentItems.map((item) => {
                const old = item.supersedes
                  ? items.find((row) => row.id === item.supersedes)
                  : null;
                return (
                  <article
                    key={item.id}
                    className={styles.sedimentCard}
                    data-testid="memory-sediment-row"
                  >
                    <div className={styles.rowHead}>
                      <StatusTag tone={statusTone(item.status)}>
                        {item.status === "pending_review"
                          ? ct("待沉淀")
                          : memoryStatusLabel(item.status)}
                      </StatusTag>
                      <span className={styles.kindTag}>{memoryKindLabel(item.kind)}</span>
                      <span className={styles.meta}>
                        {ct("置信度 {pct}% · {source}", {
                          pct: Math.round(item.confidence * 100),
                          source: item.source,
                        })}
                      </span>
                      {item.supersedes ? (
                        <span className={styles.conflictTag}>
                          {ct("与旧记忆冲突")}
                        </span>
                      ) : null}
                      <span className={styles.spacer} />
                      {item.supersedes && item.status === "pending_review" ? (
                        <>
                          <Button
                            size="sm"
                            data-testid="memory-resolve-new"
                            loading={resolveConflict.isPending}
                            onClick={() => resolveConflict.mutate(
                              { atomId: item.id, keep: "new" },
                              {
                                onSuccess: () => setNotice(ct("已保留新记忆")),
                                onError: (err) => setError(
                                  err instanceof Error ? err.message : ct("操作失败"),
                                ),
                              },
                            )}
                          >
                            {ct("保留这条")}
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            data-testid="memory-resolve-old"
                            loading={resolveConflict.isPending}
                            onClick={() => resolveConflict.mutate(
                              { atomId: item.id, keep: "old" },
                              {
                                onSuccess: () => setNotice(ct("已保留旧记忆")),
                                onError: (err) => setError(
                                  err instanceof Error ? err.message : ct("操作失败"),
                                ),
                              },
                            )}
                          >
                            {ct("保留旧条")}
                          </Button>
                        </>
                      ) : (
                        <>
                          {item.status !== "active" ? (
                            <Button
                              size="sm"
                              data-testid="memory-adopt"
                              loading={updateMemory.isPending}
                              onClick={() => review(item, "active", ct("已采纳该记忆"))}
                            >
                              {ct("采纳")}
                            </Button>
                          ) : null}
                          {item.status !== "retired" ? (
                            <Button
                              size="sm"
                              variant="outline"
                              data-testid="memory-ignore"
                              loading={updateMemory.isPending}
                              onClick={() => review(item, "retired", ct("已忽略该记忆"))}
                            >
                              {ct("忽略")}
                            </Button>
                          ) : null}
                        </>
                      )}
                    </div>
                    <p className={styles.rowText}>{item.text}</p>
                    {item.supersedes ? (
                      <p className={styles.conflictNote}>
                        {ct("旧记忆：{text}", { text: old?.text ?? item.supersedes })}
                      </p>
                    ) : null}
                    <span className={styles.rowTime}>
                      {ct("更新于 {time}", { time: formatTime(item.updatedAt) })}
                    </span>
                  </article>
                );
              })}
            </div>
          )
        )}
      </section>
    </>
  );
}

export function MemoryLongTermTab({
  agentId, setCreating, status, setStatus, kind, setKind, query, setQuery,
  memoriesQuery, filtered, items, setEditing, updateMemory, review, setDeleting,
}: {
  agentId?: string;
  setCreating: Dispatch<SetStateAction<boolean>>;
  status: "all" | MemoryStatus;
  setStatus: Dispatch<SetStateAction<"all" | MemoryStatus>>;
  kind: "all" | MemoryKind;
  setKind: Dispatch<SetStateAction<"all" | MemoryKind>>;
  query: string;
  setQuery: Dispatch<SetStateAction<string>>;
  memoriesQuery: ReturnType<typeof useMemories>;
  filtered: MemoryAtom[];
  items: MemoryAtom[];
  setEditing: Dispatch<SetStateAction<MemoryAtom | null>>;
  updateMemory: ReturnType<typeof useUpdateMemory>;
  review: (item: MemoryAtom, next: "active" | "retired", message: string) => void;
  setDeleting: Dispatch<SetStateAction<MemoryAtom | null>>;
}) {
  const ct = usePersonalizationMemoryT();
  const searchMemories = useSearchMemories();
  const [recallQuery, setRecallQuery] = useState("");
  const [recallResult, setRecallResult] = useState<MemorySearchResult | null>(null);

  function runRecall() {
    const value = recallQuery.trim();
    if (!value) return;
    searchMemories.mutate(
      { query: value, agentId },
      { onSuccess: (data) => setRecallResult(data) },
    );
  }

  return (
    <>
      <section className={styles.card} data-testid="memory-recall">
        <div className={styles.cardHead}>
          <h3>{ct("召回测试")}</h3>
          <span className={styles.cardHint}>
            {ct("按当前召回方式检索记忆，并展示“为什么记这条”的打分分解。")}
          </span>
        </div>
        <div className={styles.recallForm}>
          <input
            className={styles.search}
            type="search"
            aria-label={ct("测试记忆召回")}
            placeholder={ct("输入问题，例如：回答风格偏好")}
            data-testid="memory-recall-input"
            value={recallQuery}
            onChange={(event) => setRecallQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") runRecall();
            }}
          />
          <Button
            size="sm"
            data-testid="memory-recall-run"
            loading={searchMemories.isPending}
            disabled={!recallQuery.trim()}
            onClick={runRecall}
          >
            {ct("测试召回")}
          </Button>
        </div>
        {searchMemories.isError ? (
          <ErrorState
            message={ct("召回测试失败")}
            onRetry={() => void searchMemories.reset()}
          />
        ) : null}
        {recallResult ? (
          <div className={styles.recallResult} data-testid="memory-recall-result">
            <div className={styles.retrievalNotice} data-testid="memory-recall-mode">
              <b>
                {ct("召回方式：{label}", {
                  label: recallResult.retrieval
                    ? ct(recallResult.retrieval.label)
                    : ct("关键词召回"),
                })}
              </b>
              <span>
                {recallResult.retrieval
                  ? ct("{description}；{scoring}", {
                    description: recallResult.retrieval.description,
                    scoring: recallResult.retrieval.scoring,
                  })
                  : ct("字符/二元组重合 + 类型提示 + 置信度加权。")}
              </span>
            </div>
            {recallResult.items.length === 0 ? (
              <Empty
                title={ct("没有命中的记忆")}
                hint={ct("换一个说法，或先确认当前作用域里已有生效记忆。")}
              />
            ) : (
              <div className={styles.stack}>
                {recallResult.items.map((hit) => (
                  <article
                    key={hit.atom.id}
                    className={styles.memoryCard}
                    data-testid="memory-recall-hit"
                  >
                    <div className={styles.rowHead}>
                      <StatusTag tone={statusTone(hit.atom.status)}>
                        {memoryStatusLabel(hit.atom.status)}
                      </StatusTag>
                      <span className={styles.kindTag}>
                        {memoryKindLabel(hit.atom.kind)}
                      </span>
                      <span className={styles.meta}>
                        {ct("得分 {score}", { score: hit.score.toFixed(2) })}
                      </span>
                      <span className={styles.meta}>
                        {hit.retrievalMode === "hybrid"
                          ? ct("混合召回")
                          : ct("关键词召回")}
                      </span>
                      <span className={styles.spacer} />
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="memory-recall-edit"
                        onClick={() => setEditing(hit.atom)}
                      >
                        {ct("纠错")}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        className={pageStyles.danger}
                        data-testid="memory-recall-delete"
                        onClick={() => setDeleting(hit.atom)}
                      >
                        {ct("删除")}
                      </Button>
                    </div>
                    <p className={styles.rowText}>{hit.atom.text}</p>
                    <MemoryWhyBox hit={hit} />
                  </article>
                ))}
              </div>
            )}
          </div>
        ) : null}
      </section>

      <section className={styles.card}>
        <div className={styles.cardHead}>
          <h3>{ct("长期记忆")}</h3>
          <span className={styles.cardHint}>
            {ct("当前作用域生效中的事实、偏好和画像。")}
          </span>
          <span className={styles.spacer} />
          <Button size="sm" data-testid="memory-new" onClick={() => setCreating(true)}>
            {ct("＋ 新增记忆")}
          </Button>
        </div>
        <div className={styles.filters}>
          <div className={styles.chips}>
            {STATUSES.map(([key, label]) => (
              <Chip key={key} active={status === key} onClick={() => setStatus(key)}>
                {ct(label)}
              </Chip>
            ))}
          </div>
          <select
            className={styles.select}
            aria-label={ct("记忆类型")}
            value={kind}
            onChange={(event) => setKind(event.target.value as "all" | MemoryKind)}
          >
            <option value="all">{ct("全部类型")}</option>
            {KINDS.map((value) => (
              <option key={value} value={value}>{memoryKindLabel(value)}</option>
            ))}
          </select>
          <span className={styles.spacer} />
          <input
            className={styles.search}
            type="search"
            aria-label={ct("搜索记忆")}
            placeholder={ct("搜索记忆内容")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
        {memoriesQuery.isLoading ? <Loading label={ct("载入记忆…")} /> : (
          memoriesQuery.isError ? (
            <ErrorState
              message={ct("记忆加载失败")}
              onRetry={() => void memoriesQuery.refetch()}
            />
          ) : filtered.length === 0 ? (
            <Empty
              title={items.length === 0 ? ct("还没有记忆") : ct("没有匹配的记忆")}
              hint={items.length === 0
                ? ct("在对话里说「记住…」会生成候选记忆；也可以手动新增。")
                : ct("换个状态、类型或关键词。")}
              action={{
                label: items.length === 0 ? ct("新增记忆") : ct("清除筛选"),
                onClick: items.length === 0
                  ? () => setCreating(true)
                  : () => { setStatus("active"); setKind("all"); setQuery(""); },
              }}
            />
          ) : (
            <div className={styles.stack}>
              {filtered.map((item) => (
                <article
                  key={item.id}
                  className={styles.memoryCard}
                  data-testid="memory-row"
                >
                  <div className={styles.rowHead}>
                    <StatusTag tone={statusTone(item.status)}>
                      {memoryStatusLabel(item.status)}
                    </StatusTag>
                    <span className={styles.kindTag}>{memoryKindLabel(item.kind)}</span>
                    <span className={styles.meta}>{item.source}</span>
                    <span className={styles.spacer} />
                    <span className={styles.meta}>
                      {ct("置信度 {pct}%", {
                        pct: Math.round(item.confidence * 100),
                      })}
                    </span>
                  </div>
                  <p className={styles.rowText}>{item.text}</p>
                  <div className={styles.rowFoot}>
                    <span>{formatTime(item.updatedAt)}</span>
                    <span className={styles.spacer} />
                    <Button
                      size="sm"
                      variant="ghost"
                      data-testid="memory-edit"
                      onClick={() => setEditing(item)}
                    >
                      {ct("纠错")}
                    </Button>
                    {item.status === "active" ? (
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="memory-retire"
                        disabled={updateMemory.isPending}
                        onClick={() => review(item, "retired", ct("已退休该记忆"))}
                      >
                        {ct("退休")}
                      </Button>
                    ) : (
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={updateMemory.isPending}
                        onClick={() => review(item, "active", ct("已恢复该记忆"))}
                      >
                        {ct("恢复")}
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant="ghost"
                      className={pageStyles.danger}
                      data-testid="memory-delete"
                      onClick={() => setDeleting(item)}
                    >
                      {ct("删除")}
                    </Button>
                  </div>
                </article>
              ))}
            </div>
          )
        )}
      </section>
    </>
  );
}

export function MemoryTreeTab({
  activeCount, rebuildTopics, setRebuildOpen, topicsQuery, openTopics,
  toggleTopic, openTopicEditor, setDeletingTopic,
}: {
  activeCount: number;
  rebuildTopics: ReturnType<typeof useRebuildTopics>;
  setRebuildOpen: Dispatch<SetStateAction<boolean>>;
  topicsQuery: ReturnType<typeof useMemoryTopics>;
  openTopics: string[];
  toggleTopic: (topicId: string) => void;
  openTopicEditor: (topic: MemoryTopic) => void;
  setDeletingTopic: Dispatch<SetStateAction<MemoryTopic | null>>;
}) {
  const ct = usePersonalizationMemoryT();
  return (
    <>
      <section className={styles.card}>
        <div className={styles.cardHead}>
          <h3>{ct("记忆树")}</h3>
          <span className={styles.cardHint}>
            {ct("把生效中的原子记忆按主题聚合；重建会重置手动改过的标题。")}
          </span>
          <span className={styles.spacer} />
          <Button
            size="sm"
            variant="outline"
            data-testid="memory-tree-rebuild"
            disabled={activeCount === 0}
            loading={rebuildTopics.isPending}
            onClick={() => setRebuildOpen(true)}
          >
            {ct("重建记忆树")}
          </Button>
        </div>

        {topicsQuery.isLoading ? (
          <Loading label={ct("载入记忆树…")} />
        ) : topicsQuery.isError ? (
          <ErrorState
            message={ct("记忆树加载失败")}
            onRetry={() => void topicsQuery.refetch()}
          />
        ) : (topicsQuery.data?.items ?? []).length === 0 ? (
          <Empty
            title={activeCount ? ct("还没有构建记忆树") : ct("还没有可聚类的记忆")}
            hint={activeCount
              ? ct("当前有 {n} 条生效记忆，构建后会按主题聚合。", { n: activeCount })
              : ct("先在长期记忆里新增，或等对话提取出记忆后再来看。")}
            action={activeCount ? {
              label: ct("构建记忆树"),
              onClick: () => setRebuildOpen(true),
            } : undefined}
          />
        ) : (
          <div className={styles.topicList}>
            {(topicsQuery.data?.items ?? []).map((topic) => {
              const open = openTopics.includes(topic.topicId);
              return (
                <article
                  key={topic.topicId}
                  className={styles.topic}
                  data-testid="memory-topic"
                >
                  <button
                    type="button"
                    className={styles.topicHead}
                    aria-expanded={open}
                    onClick={() => toggleTopic(topic.topicId)}
                  >
                    <span
                      className={styles.topicDot}
                      style={{ background: KIND_COLORS[topic.kind] }}
                    />
                    <span className={styles.topicIdentity}>
                      <b>{topic.title}</b>
                      <small>
                        {ct("{kind} · {n} 条 · 置信度 {pct}%", {
                          kind: memoryKindLabel(topic.kind),
                          n: topic.atomCount,
                          pct: Math.round(topic.confidence * 100),
                        })}
                      </small>
                    </span>
                    <span className={styles.spacer} />
                    <span className={styles.topicChevron}>
                      {open ? ct("收起") : ct("展开")}
                    </span>
                  </button>
                  {open ? (
                    <div className={styles.topicBody}>
                      <p className={styles.topicSummary}>
                        {topic.summary || ct("暂无摘要")}
                      </p>
                      <ul className={styles.topicAtoms}>
                        {topic.atoms.map((atom) => (
                          <li key={atom.id}>
                            <span
                              className={styles.atomDot}
                              style={{ background: KIND_COLORS[atom.kind] }}
                            />
                            <p>{atom.text}</p>
                            <time>{formatTime(atom.updatedAt)}</time>
                          </li>
                        ))}
                      </ul>
                      <div className={styles.topicActions}>
                        <span className={styles.topicBuiltAt}>
                          {ct("构建于 {time}", { time: formatTime(topic.builtAt) })}
                        </span>
                        <span className={styles.spacer} />
                        <Button
                          size="sm"
                          variant="ghost"
                          data-testid="memory-topic-edit"
                          onClick={() => openTopicEditor(topic)}
                        >
                          {ct("重命名")}
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          className={pageStyles.danger}
                          data-testid="memory-topic-delete"
                          onClick={() => setDeletingTopic(topic)}
                        >
                          {ct("删除主题")}
                        </Button>
                      </div>
                    </div>
                  ) : null}
                </article>
              );
            })}
          </div>
        )}
      </section>
    </>
  );
}
