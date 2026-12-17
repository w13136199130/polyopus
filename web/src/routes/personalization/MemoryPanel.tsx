import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import {
  Button, Chip, Dialog, Drawer, Empty, ErrorState, Loading, StatusTag, Toast,
} from "@/components/ui";
import { useSession } from "@/lib/auth/session";
import type {
  MemoryAtom, MemoryKind, MemoryStatus, MemoryTopic,
} from "@/lib/api/wire";
import {
  memoryKindLabel,
  memoryStatusLabel,
  useCreateEmotion,
  useCreateMemory,
  useDeleteEmotion,
  useDeleteMemory,
  useDeleteTopic,
  useEmotionDiary,
  useMemories,
  useMemoryEvents,
  useMemoryPause,
  useMemorySummary,
  useMemoryTopics,
  useRebuildTopics,
  useResolveConflict,
  useUpdateMemory,
  useUpdateTopic,
} from "@/features/memory/api";
import { useDeleteThread, useThreads } from "@/features/chat/api";
import icons from "@/layouts/icons";
import { MemorySettingsTab } from "./MemorySettingsTab";
import { ProactiveCareTab } from "./ProactiveCareTab";
import pageStyles from "./PersonalizationPage.module.css";
import styles from "./MemoryPanel.module.css";

type Tab =
  | "overview" | "tree" | "profile" | "strong" | "userfile" | "emotion"
  | "care" | "sediment" | "events" | "threads" | "longterm" | "settings";

const TABS: Array<[Tab, string, keyof typeof icons]> = [
  ["overview", "概览", "spark"],
  ["tree", "记忆树", "folder"],
  ["profile", "用户画像", "users"],
  ["strong", "强记忆", "shield"],
  ["userfile", "用户档案", "book"],
  ["emotion", "情绪日记", "chat"],
  ["care", "主动关怀", "send"],
  ["sediment", "记忆沉淀", "inbox"],
  ["events", "整理记录", "clock"],
  ["threads", "对话记录", "folder"],
  ["longterm", "长期记忆", "database"],
  ["settings", "设置", "sliders"],
];

const KINDS: MemoryKind[] = ["preference", "fact", "profile", "episode", "skill"];
const KIND_COLORS: Record<MemoryKind, string> = {
  fact: "#1677FF",
  preference: "#722ED1",
  episode: "#FA8C16",
  profile: "#13C2C2",
  skill: "#52C41A",
};
const STATUSES: Array<["all" | MemoryStatus, string]> = [
  ["all", "全部"],
  ["active", "生效中"],
  ["retired", "已退休"],
];

const SEDIMENT_STATUSES: Array<
  ["all" | "active" | "pending_review" | "retired", string]
> = [
  ["all", "全部"],
  ["pending_review", "待沉淀"],
  ["active", "已采纳"],
  ["retired", "已忽略"],
];

const EMOTION_MOODS: Array<[string, string, string]> = [
  ["happy", "开心", "😊"],
  ["calm", "平静", "😌"],
  ["tired", "疲惫", "😴"],
  ["anxious", "焦虑", "😰"],
  ["excited", "兴奋", "🤩"],
  ["sad", "低落", "😔"],
];

const EVENT_LABELS: Record<string, string> = {
  promoted: "采纳",
  deleted: "忽略/删除",
  merged: "合并",
  superseded: "被替代",
  raw: "原始素材",
  candidate: "候选",
};

function statusTone(status: string): "green" | "amber" | "neutral" {
  if (status === "active") return "green";
  if (status === "pending_review") return "amber";
  return "neutral";
}

function formatTime(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  });
}

function dayLabel(value: string): string {
  return value.slice(5).replace("-", "/");
}

function emptyGrowth(): Array<{ date: string; count: number }> {
  const days: Array<{ date: string; count: number }> = [];
  const now = new Date();
  for (let offset = 6; offset >= 0; offset -= 1) {
    const day = new Date(now);
    day.setDate(now.getDate() - offset);
    days.push({ date: day.toISOString().slice(0, 10), count: 0 });
  }
  return days;
}

function memoryFile(items: MemoryAtom[]): string {
  const lines = [
    "# MEMORY.md",
    "",
    "> 由记忆服务生成（仅生效中的记忆）；每个会话开始时加载一次。",
    "> 修改请到「长期记忆」或「记忆沉淀」处理具体条目。",
    "",
  ];
  if (items.length === 0) {
    lines.push("_暂无记忆。_", "");
    return lines.join("\n");
  }
  for (const kind of KINDS) {
    const group = items.filter((item) => item.kind === kind);
    if (!group.length) continue;
    lines.push(`## ${memoryKindLabel(kind)}（${group.length}）`, "");
    for (const item of group) {
      lines.push(
        `- ${item.text}（置信 ${item.confidence.toFixed(2)} · 来源 ${item.source}）`,
      );
    }
    lines.push("");
  }
  return lines.join("\n");
}

function userFile(user: ReturnType<typeof useSession>["user"]): string {
  const prefs = Object.entries(user?.notificationPrefs ?? {})
    .map(([key, value]) => `${key}=${value ? "开" : "关"}`)
    .join("，");
  return [
    "# USER.md",
    "",
    "> 由账号资料生成；每个会话开始时加载一次。修改请到「设置 → 账号」。",
    "",
    `- 用户名：${user?.username ?? "—"}`,
    `- 显示名：${user?.displayName ?? "—"}`,
    `- 租户：${user?.tenantId ?? "—"}`,
    `- 角色：${(user?.roles ?? []).join("、") || "—"}`,
    `- 通知偏好：${prefs || "默认"}`,
    "",
  ].join("\n");
}

/** 个性化 · 记忆：Octop 风格的概览 / 沉淀 / 长期 / 画像 / 文件视图。 */
export function MemoryPanel({ agentId }: { agentId?: string } = {}) {
  const memoriesQuery = useMemories({ agentId });
  const summaryQuery = useMemorySummary(agentId);
  const pauseQuery = useMemoryPause();
  const createMemory = useCreateMemory();
  const updateMemory = useUpdateMemory();
  const deleteMemory = useDeleteMemory();
  const eventsQuery = useMemoryEvents(agentId);
  const emotionsQuery = useEmotionDiary(agentId);
  const resolveConflict = useResolveConflict();
  const createEmotion = useCreateEmotion(agentId);
  const deleteEmotion = useDeleteEmotion(agentId);
  const threadsQuery = useThreads();
  const deleteThread = useDeleteThread();
  const { user } = useSession();

  const [tab, setTab] = useState<Tab>("overview");
  const [status, setStatus] = useState<"all" | MemoryStatus>("active");
  const [kind, setKind] = useState<"all" | MemoryKind>("all");
  const [query, setQuery] = useState("");
  const [sedimentStatus, setSedimentStatus] = useState<
    "all" | "active" | "pending_review" | "retired"
  >("all");
  const [sedimentKind, setSedimentKind] = useState<"all" | MemoryKind>("all");
  const [eventKind, setEventKind] = useState("all");
  const [emotionMood, setEmotionMood] = useState("calm");
  const [emotionNote, setEmotionNote] = useState("");
  const [deletingEmotion, setDeletingEmotion] = useState<
    { entryId: string; note: string } | null
  >(null);
  const [threadQuery, setThreadQuery] = useState("");
  const [threadPage, setThreadPage] = useState(0);
  const [deletingThread, setDeletingThread] = useState<
    { threadId: string; title: string } | null
  >(null);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<MemoryAtom | null>(null);
  const [deleting, setDeleting] = useState<MemoryAtom | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [openTopics, setOpenTopics] = useState<string[]>([]);
  const [rebuildOpen, setRebuildOpen] = useState(false);
  const [editingTopic, setEditingTopic] = useState<MemoryTopic | null>(null);
  const [topicTitle, setTopicTitle] = useState("");
  const [topicSummary, setTopicSummary] = useState("");
  const [deletingTopic, setDeletingTopic] = useState<MemoryTopic | null>(null);

  const topicsQuery = useMemoryTopics(agentId);
  const rebuildTopics = useRebuildTopics(agentId);
  const updateTopic = useUpdateTopic(agentId);
  const deleteTopic = useDeleteTopic(agentId);

  useEffect(() => {
    setOpenTopics((current) => {
      if (current.length) return current;
      const first = topicsQuery.data?.items[0];
      return first ? [first.topicId] : [];
    });
  }, [topicsQuery.data]);

  const items = useMemo(() => memoriesQuery.data?.items ?? [], [memoriesQuery.data]);
  const activeItems = useMemo(
    () => items.filter((item) => item.status === "active"),
    [items],
  );
  const pendingItems = useMemo(
    () => items.filter((item) => item.status === "pending_review"),
    [items],
  );

  const summary = summaryQuery.data;
  const activeCount = summary?.active ?? activeItems.length;
  const pendingCount = summary?.pending ?? pendingItems.length;
  const totalCount = summary?.total ?? items.length;
  const newLast7Days = summary?.newLast7Days ?? 0;
  const growth = summary?.growth ?? emptyGrowth();
  const recent = summary?.recent ?? items.slice(0, 6);
  const byKind = summary?.byKind ?? Object.fromEntries(
    KINDS.map((value) => [
      value, items.filter((item) => item.kind === value).length,
    ]),
  );
  const keyTopics = summary?.activeByKind
    ? Object.values(summary.activeByKind).filter((count) => count > 0).length
    : new Set(activeItems.map((item) => item.kind)).size;
  const kindTotal = Object.values(byKind).reduce(
    (total, count) => total + count, 0,
  );

  const paused = pauseQuery.data?.paused ?? false;

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return items.filter((item) => {
      if (item.status === "pending_review") return false;
      if (status !== "all" && item.status !== status) return false;
      if (kind !== "all" && item.kind !== kind) return false;
      if (needle && !item.text.toLowerCase().includes(needle)) return false;
      return true;
    });
  }, [items, status, kind, query]);

  const sedimentItems = useMemo(
    () => items.filter((item) => {
      if (sedimentStatus !== "all" && item.status !== sedimentStatus) return false;
      if (sedimentKind !== "all" && item.kind !== sedimentKind) return false;
      return true;
    }),
    [items, sedimentStatus, sedimentKind],
  );

  const events = useMemo(
    () => eventsQuery.data?.items ?? [],
    [eventsQuery.data],
  );
  const eventGroups = useMemo(() => {
    const groups = new Map<string, typeof events>();
    for (const event of events) {
      if (eventKind !== "all" && event.kind !== eventKind) continue;
      const day = (event.createdAt ?? "").slice(0, 10) || "未知日期";
      const list = groups.get(day) ?? [];
      list.push(event);
      groups.set(day, list);
    }
    return [...groups.entries()];
  }, [events, eventKind]);

  const emotions = emotionsQuery.data?.items ?? [];

  const threads = useMemo(() => {
    const needle = threadQuery.trim().toLowerCase();
    return (threadsQuery.data?.items ?? [])
      .filter((thread) => !agentId || thread.agentId === agentId)
      .filter((thread) => !needle
        || `${thread.threadId} ${thread.title}`.toLowerCase().includes(needle));
  }, [threadsQuery.data, agentId, threadQuery]);
  const threadPageSize = 20;
  const threadPageCount = Math.max(1, Math.ceil(threads.length / threadPageSize));
  const pageThreads = threads.slice(
    threadPage * threadPageSize,
    (threadPage + 1) * threadPageSize,
  );

  function refresh() {
    void memoriesQuery.refetch();
    void summaryQuery.refetch();
  }

  function review(
    item: MemoryAtom, next: "active" | "retired", message: string,
  ) {
    updateMemory.mutate(
      { atomId: item.id, status: next, reason: "user_review" },
      {
        onSuccess: () => setNotice(message),
        onError: (cause) => setError(
          cause instanceof Error ? cause.message : "操作失败",
        ),
      },
    );
  }

  function toggleTopic(topicId: string) {
    setOpenTopics((current) => (
      current.includes(topicId)
        ? current.filter((item) => item !== topicId)
        : [...current, topicId]
    ));
  }

  function openTopicEditor(topic: MemoryTopic) {
    setEditingTopic(topic);
    setTopicTitle(topic.title);
    setTopicSummary(topic.summary);
  }

  function runRebuild() {
    rebuildTopics.mutate(undefined, {
      onSuccess: (data) => {
        setRebuildOpen(false);
        setOpenTopics(data.items[0] ? [data.items[0].topicId] : []);
        setNotice(`已重建 ${data.items.length} 个主题`);
      },
      onError: (cause) => {
        setRebuildOpen(false);
        setError(cause instanceof Error ? cause.message : "重建失败");
      },
    });
  }

  function saveTopic() {
    if (!editingTopic) return;
    updateTopic.mutate(
      {
        topicId: editingTopic.topicId,
        body: { title: topicTitle.trim(), summary: topicSummary.trim() },
      },
      {
        onSuccess: () => {
          setEditingTopic(null);
          setNotice("已更新主题");
        },
        onError: (cause) => setError(
          cause instanceof Error ? cause.message : "更新失败",
        ),
      },
    );
  }

  function removeTopic() {
    if (!deletingTopic) return;
    deleteTopic.mutate(deletingTopic.topicId, {
      onSuccess: () => {
        setDeletingTopic(null);
        setNotice("已删除主题，原子记忆仍保留");
      },
      onError: (cause) => {
        setDeletingTopic(null);
        setError(cause instanceof Error ? cause.message : "删除失败");
      },
    });
  }

  const gradient = useMemo(() => {
    if (kindTotal === 0) return "var(--surface-3, var(--surface-2))";
    let cursor = 0;
    const parts: string[] = [];
    for (const value of KINDS) {
      const count = byKind[value] ?? 0;
      if (!count) continue;
      const span = (count / kindTotal) * 100;
      parts.push(
        `${KIND_COLORS[value]} ${cursor.toFixed(2)}% ${(cursor + span).toFixed(2)}%`,
      );
      cursor += span;
    }
    return `conic-gradient(${parts.join(", ")})`;
  }, [byKind, kindTotal]);

  return (
    <div className={styles.panel}>
      <nav className={styles.tabs} aria-label="记忆功能">
        {TABS.map(([key, label, icon]) => (
          <button
            key={key}
            type="button"
            className={`${styles.tab} ${tab === key ? styles.tabOn : ""}`}
            aria-pressed={tab === key}
            data-testid={`memory-tab-${key}`}
            onClick={() => setTab(key)}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d={icons[icon]} />
            </svg>
            {label}
            {key === "sediment" && pendingCount > 0 ? (
              <span className={styles.tabBadge}>{pendingCount}</span>
            ) : null}
          </button>
        ))}
      </nav>

      <Toast
        message={error ?? notice}
        tone={error ? "error" : "success"}
        onClose={() => {
          setError(null);
          setNotice(null);
        }}
      />

      {tab === "overview" ? (
        <>
          <section className={styles.hero}>
            <span className={styles.heroIcon}>
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d={icons.cpu} />
              </svg>
            </span>
            <div className={styles.heroText}>
              <h2>
                记忆概览
                <span
                  className={`${styles.runState} ${
                    paused ? styles.runPaused : ""
                  }`}
                >
                  {paused ? "● 已暂停写入" : "● 记忆运行中"}
                </span>
              </h2>
              <p>快速了解当前专家记住了什么，以及记忆处理是否正常。</p>
            </div>
            <div className={styles.heroActions}>
              <Button size="sm" variant="outline" onClick={() => setTab("settings")}>
                设置
              </Button>
              <Button
                size="sm"
                variant="outline"
                loading={summaryQuery.isFetching}
                onClick={refresh}
              >
                刷新
              </Button>
              <Button size="sm" data-testid="memory-new" onClick={() => setCreating(true)}>
                ＋ 新增记忆
              </Button>
            </div>
          </section>

          <div className={styles.stats}>
            <article className={styles.stat} data-testid="memory-stat-active">
              <span className={styles.statIcon} style={{ color: "#722ED1" }}>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.database} /></svg>
              </span>
              <div className={styles.statBody}>
                <small>长期记忆</small>
                <b>{activeCount}</b>
              </div>
              {newLast7Days > 0 ? (
                <em className={styles.statDelta}>+{newLast7Days} / 7天</em>
              ) : null}
            </article>
            <article className={styles.stat}>
              <span className={styles.statIcon} style={{ color: "#8B5CF6" }}>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.spark} /></svg>
              </span>
              <div className={styles.statBody}>
                <small>关键类型</small>
                <b>{keyTopics}</b>
              </div>
            </article>
            <article className={styles.stat}>
              <span className={styles.statIcon} style={{ color: "#3B82F6" }}>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.chat} /></svg>
              </span>
              <div className={styles.statBody}>
                <small>对话记忆</small>
                <b>{byKind.episode ?? 0}</b>
              </div>
            </article>
            <article className={styles.stat} data-testid="memory-stat-pending">
              <span className={styles.statIcon} style={{ color: "#F59E0B" }}>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icons.clock} /></svg>
              </span>
              <div className={styles.statBody}>
                <small>待沉淀</small>
                <b>{pendingCount}</b>
              </div>
            </article>
          </div>

          <section className={styles.card}>
            <div className={styles.cardHead}>
              <h3>记忆流水线</h3>
              <span className={styles.cardHint}>
                对话记忆在会话结束后自动提取；确认后进入长期记忆。
              </span>
            </div>
            <div className={styles.pipeline}>
              <div><b>{totalCount}</b><span>全部记忆</span></div>
              <i className={styles.pipeArrow}>→</i>
              <div><b>{pendingCount}</b><span>待沉淀</span></div>
              <i className={styles.pipeArrow}>→</i>
              <div><b>{activeCount}</b><span>已沉淀</span></div>
              <div className={styles.pipelineMeta}>
                近 7 天新增 {newLast7Days} 条 · 最近更新
                {" "}{recent[0] ? formatTime(recent[0].updatedAt) : "暂无"}
              </div>
            </div>
          </section>

          <div className={styles.charts}>
            <section className={styles.card}>
              <div className={styles.cardHead}>
                <h3>近 7 天记忆增长</h3>
                <span className={styles.cardHint}>按创建时间统计</span>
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
                <h3>记忆类型</h3>
                <span className={styles.cardHint}>全部记忆</span>
              </div>
              <div className={styles.donutRow}>
                <div
                  className={styles.donut}
                  style={{ background: gradient }}
                  data-testid="memory-donut"
                >
                  <span><b>{kindTotal}</b><small>条记忆</small></span>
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
                <h3>最近更新</h3>
                <span className={styles.cardHint}>来自当前作用域</span>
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
      ) : null}

      {tab === "sediment" ? (
        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>记忆沉淀</h3>
            <span className={styles.cardHint}>
              审阅提取出的记忆；采纳后进入长期记忆，忽略后退休。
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
                  {label}
                </Chip>
              ))}
            </div>
            <select
              className={styles.select}
              aria-label="沉淀类型"
              value={sedimentKind}
              onChange={(event) => setSedimentKind(
                event.target.value as "all" | MemoryKind,
              )}
            >
              <option value="all">全部类型</option>
              {KINDS.map((value) => (
                <option key={value} value={value}>{memoryKindLabel(value)}</option>
              ))}
            </select>
          </div>
          {memoriesQuery.isLoading ? <Loading label="载入记忆沉淀…" /> : (
            sedimentItems.length === 0 ? (
              <Empty
                title="没有符合条件的记忆"
                hint="对话结束后会自动提取候选；也可以手动新增一条。"
                action={{ label: "新增记忆", onClick: () => setCreating(true) }}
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
                            ? "待沉淀"
                            : memoryStatusLabel(item.status)}
                        </StatusTag>
                        <span className={styles.kindTag}>{memoryKindLabel(item.kind)}</span>
                        <span className={styles.meta}>
                          置信度 {Math.round(item.confidence * 100)}% · {item.source}
                        </span>
                        {item.supersedes ? (
                          <span className={styles.conflictTag}>与旧记忆冲突</span>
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
                                  onSuccess: () => setNotice("已保留新记忆"),
                                  onError: (err) => setError(
                                    err instanceof Error ? err.message : "操作失败",
                                  ),
                                },
                              )}
                            >
                              保留这条
                            </Button>
                            <Button
                              size="sm"
                              variant="outline"
                              data-testid="memory-resolve-old"
                              loading={resolveConflict.isPending}
                              onClick={() => resolveConflict.mutate(
                                { atomId: item.id, keep: "old" },
                                {
                                  onSuccess: () => setNotice("已保留旧记忆"),
                                  onError: (err) => setError(
                                    err instanceof Error ? err.message : "操作失败",
                                  ),
                                },
                              )}
                            >
                              保留旧条
                            </Button>
                          </>
                        ) : (
                          <>
                            {item.status !== "active" ? (
                              <Button
                                size="sm"
                                data-testid="memory-adopt"
                                loading={updateMemory.isPending}
                                onClick={() => review(item, "active", "已采纳该记忆")}
                              >
                                采纳
                              </Button>
                            ) : null}
                            {item.status !== "retired" ? (
                              <Button
                                size="sm"
                                variant="outline"
                                data-testid="memory-ignore"
                                loading={updateMemory.isPending}
                                onClick={() => review(item, "retired", "已忽略该记忆")}
                              >
                                忽略
                              </Button>
                            ) : null}
                          </>
                        )}
                      </div>
                      <p className={styles.rowText}>{item.text}</p>
                      {item.supersedes ? (
                        <p className={styles.conflictNote}>
                          旧记忆：{old?.text ?? item.supersedes}
                        </p>
                      ) : null}
                      <span className={styles.rowTime}>
                        更新于 {formatTime(item.updatedAt)}
                      </span>
                    </article>
                  );
                })}
              </div>
            )
          )}
        </section>
      ) : null}

      {tab === "longterm" ? (
        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>长期记忆</h3>
            <span className={styles.cardHint}>
              当前作用域生效中的事实、偏好和画像。
            </span>
            <span className={styles.spacer} />
            <Button size="sm" data-testid="memory-new" onClick={() => setCreating(true)}>
              ＋ 新增记忆
            </Button>
          </div>
          <div className={styles.filters}>
            <div className={styles.chips}>
              {STATUSES.map(([key, label]) => (
                <Chip key={key} active={status === key} onClick={() => setStatus(key)}>
                  {label}
                </Chip>
              ))}
            </div>
            <select
              className={styles.select}
              aria-label="记忆类型"
              value={kind}
              onChange={(event) => setKind(event.target.value as "all" | MemoryKind)}
            >
              <option value="all">全部类型</option>
              {KINDS.map((value) => (
                <option key={value} value={value}>{memoryKindLabel(value)}</option>
              ))}
            </select>
            <span className={styles.spacer} />
            <input
              className={styles.search}
              type="search"
              aria-label="搜索记忆"
              placeholder="搜索记忆内容"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          {memoriesQuery.isLoading ? <Loading label="载入记忆…" /> : (
            memoriesQuery.isError ? (
              <ErrorState
                message="记忆加载失败"
                onRetry={() => void memoriesQuery.refetch()}
              />
            ) : filtered.length === 0 ? (
              <Empty
                title={items.length === 0 ? "还没有记忆" : "没有匹配的记忆"}
                hint={items.length === 0
                  ? "在对话里说「记住…」会生成候选记忆；也可以手动新增。"
                  : "换个状态、类型或关键词。"}
                action={{
                  label: items.length === 0 ? "新增记忆" : "清除筛选",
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
                        置信度 {Math.round(item.confidence * 100)}%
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
                        纠错
                      </Button>
                      {item.status === "active" ? (
                        <Button
                          size="sm"
                          variant="ghost"
                          data-testid="memory-retire"
                          disabled={updateMemory.isPending}
                          onClick={() => review(item, "retired", "已退休该记忆")}
                        >
                          退休
                        </Button>
                      ) : (
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={updateMemory.isPending}
                          onClick={() => review(item, "active", "已恢复该记忆")}
                        >
                          恢复
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="ghost"
                        className={pageStyles.danger}
                        data-testid="memory-delete"
                        onClick={() => setDeleting(item)}
                      >
                        删除
                      </Button>
                    </div>
                  </article>
                ))}
              </div>
            )
          )}
        </section>
      ) : null}

      {tab === "tree" ? (
        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>记忆树</h3>
            <span className={styles.cardHint}>
              把生效中的原子记忆按主题聚合；重建会重置手动改过的标题。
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
              重建记忆树
            </Button>
          </div>

          {topicsQuery.isLoading ? (
            <Loading label="载入记忆树…" />
          ) : topicsQuery.isError ? (
            <ErrorState
              message="记忆树加载失败"
              onRetry={() => void topicsQuery.refetch()}
            />
          ) : (topicsQuery.data?.items ?? []).length === 0 ? (
            <Empty
              title={activeCount ? "还没有构建记忆树" : "还没有可聚类的记忆"}
              hint={activeCount
                ? `当前有 ${activeCount} 条生效记忆，构建后会按主题聚合。`
                : "先在长期记忆里新增，或等对话提取出记忆后再来看。"}
              action={activeCount ? {
                label: "构建记忆树",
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
                          {memoryKindLabel(topic.kind)} · {topic.atomCount} 条 ·
                          置信度 {Math.round(topic.confidence * 100)}%
                        </small>
                      </span>
                      <span className={styles.spacer} />
                      <span className={styles.topicChevron}>
                        {open ? "收起" : "展开"}
                      </span>
                    </button>
                    {open ? (
                      <div className={styles.topicBody}>
                        <p className={styles.topicSummary}>
                          {topic.summary || "暂无摘要"}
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
                            构建于 {formatTime(topic.builtAt)}
                          </span>
                          <span className={styles.spacer} />
                          <Button
                            size="sm"
                            variant="ghost"
                            data-testid="memory-topic-edit"
                            onClick={() => openTopicEditor(topic)}
                          >
                            重命名
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            className={pageStyles.danger}
                            data-testid="memory-topic-delete"
                            onClick={() => setDeletingTopic(topic)}
                          >
                            删除主题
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
      ) : null}

      {tab === "profile" ? (
        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>关于你</h3>
            <span className={styles.cardHint}>长期稳定的偏好与事实，只有生效中的记忆会进入画像。</span>
          </div>
          {activeItems.length === 0 ? (
            <Empty
              title="还没有可用的用户画像"
              hint="先新增或采纳一些长期记忆。"
              action={{ label: "去长期记忆", onClick: () => setTab("longterm") }}
            />
          ) : (
            <div className={styles.profileGroups}>
              {KINDS.map((value) => {
                const group = activeItems.filter((item) => item.kind === value);
                if (!group.length) return null;
                return (
                  <section key={value} className={styles.profileGroup}>
                    <div className={styles.profileHead}>
                      <i style={{ background: KIND_COLORS[value] }} />
                      <b>{memoryKindLabel(value)}</b>
                      <span>{group.length} 条</span>
                    </div>
                    <div className={styles.stack}>
                      {group.map((item) => (
                        <article key={item.id} className={styles.profileRow}>
                          <p>{item.text}</p>
                          <div className={styles.rowFoot}>
                            <span>{item.source}</span>
                            <span>置信度 {Math.round(item.confidence * 100)}%</span>
                            <span className={styles.spacer} />
                            <time>{formatTime(item.updatedAt)}</time>
                          </div>
                        </article>
                      ))}
                    </div>
                  </section>
                );
              })}
            </div>
          )}
        </section>
      ) : null}

      {tab === "strong" ? (
        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>强记忆（MEMORY.md）</h3>
            <span className={styles.cardHint}>
              每个会话开始时加载一次；这里是只读投影，修改请处理具体记忆条目。
            </span>
            <span className={styles.spacer} />
            <Button
              size="sm"
              variant="outline"
              onClick={() => setTab("longterm")}
            >
              编辑记忆
            </Button>
          </div>
          <pre
            className={styles.filePre}
            data-testid="profile-file-MEMORY.md"
          >
            {memoryFile(activeItems)}
          </pre>
        </section>
      ) : null}

      {tab === "userfile" ? (
        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>用户档案（USER.md）</h3>
            <span className={styles.cardHint}>
              账号级只读视图，不按专家共享；修改请到账号设置。
            </span>
          </div>
          <pre
            className={styles.filePre}
            data-testid="profile-file-USER.md"
          >
            {user ? userFile(user) : "未登录"}
          </pre>
        </section>
      ) : null}

      {tab === "emotion" ? (
        <section className={styles.card}>
          <div className={styles.emotionBanner}>
            <b>这里记录你与 PolyOpus 相处中的情绪和小故事。</b>
            <span>
              目前为手动记录，不会用于常规对话引用；后续可用于周/月小结。
            </span>
          </div>
          <div className={styles.emotionComposer}>
            <div className={styles.moodRow}>
              {EMOTION_MOODS.map(([key, label, emoji]) => (
                <button
                  key={key}
                  type="button"
                  className={`${styles.moodChip} ${
                    emotionMood === key ? styles.moodChipOn : ""
                  }`}
                  data-testid={`memory-emotion-mood-${key}`}
                  onClick={() => setEmotionMood(key)}
                >
                  <span>{emoji}</span>{label}
                </button>
              ))}
            </div>
            <textarea
              className={styles.emotionInput}
              data-testid="memory-emotion-note"
              rows={3}
              value={emotionNote}
              placeholder="今天有什么想记下来的？一件小事、一个念头都可以。"
              onChange={(event) => setEmotionNote(event.target.value)}
            />
            <div className={styles.rowFoot}>
              <span className={styles.cardHint}>
                {agentId ? "记录到当前专家" : "记录到账号"}
              </span>
              <span className={styles.spacer} />
              <Button
                size="sm"
                data-testid="memory-emotion-save"
                loading={createEmotion.isPending}
                disabled={!emotionNote.trim()}
                onClick={() => {
                  createEmotion.mutate(
                    { mood: emotionMood, note: emotionNote.trim(), agentId },
                    {
                      onSuccess: () => {
                        setEmotionNote("");
                        setNotice("已记录今天的心情");
                      },
                      onError: (err) => setError(
                        err instanceof Error ? err.message : "记录失败",
                      ),
                    },
                  );
                }}
              >
                记录今天
              </Button>
            </div>
          </div>
          {emotionsQuery.isLoading ? <Loading label="载入情绪日记…" /> : (
            emotions.length === 0 ? (
              <Empty
                title="暂无数据"
                hint="还没有情绪记录；写下今天的心情试试。"
              />
            ) : (
              <div className={styles.stack}>
                {emotions.map((entry) => {
                  const mood = EMOTION_MOODS.find(
                    ([key]) => key === entry.mood,
                  );
                  return (
                    <article
                      key={entry.entryId}
                      className={styles.emotionEntry}
                      data-testid="memory-emotion-row"
                    >
                      <div className={styles.rowHead}>
                        <span className={styles.emotionMood}>
                          {mood?.[2] ?? "🙂"} {mood?.[1] ?? entry.mood}
                        </span>
                        <span className={styles.meta}>
                          {formatTime(entry.createdAt)}
                        </span>
                        <span className={styles.spacer} />
                        <Button
                          size="sm"
                          variant="ghost"
                          data-testid="memory-emotion-delete"
                          onClick={() => setDeletingEmotion(entry)}
                        >
                          删除
                        </Button>
                      </div>
                      <p className={styles.rowText}>{entry.note}</p>
                    </article>
                  );
                })}
              </div>
            )
          )}
        </section>
      ) : null}

      {tab === "care" ? (
        <ProactiveCareTab
          agentId={agentId}
          onNotice={(message) => setNotice(message)}
          onError={(message) => setError(message)}
        />
      ) : null}

      {tab === "events" ? (
        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>整理记录</h3>
            <span className={styles.cardHint}>记忆被采纳、忽略或删除的审计时间线。</span>
            <span className={styles.spacer} />
            <select
              className={styles.select}
              aria-label="整理记录类型"
              value={eventKind}
              onChange={(event) => setEventKind(event.target.value)}
            >
              <option value="all">全部记录</option>
              <option value="promoted">采纳</option>
              <option value="deleted">忽略/删除</option>
            </select>
          </div>
          {eventsQuery.isLoading ? <Loading label="载入整理记录…" /> : (
            eventGroups.length === 0 ? (
              <Empty
                title="暂无整理记录"
                hint="采纳、忽略或删除记忆后会出现在这里。"
              />
            ) : (
              <div className={styles.timeline}>
                {eventGroups.map(([day, group]) => (
                  <section key={day} className={styles.timelineGroup}>
                    <h4>{day}</h4>
                    <div className={styles.stack}>
                      {group.map((event) => (
                        <article
                          key={event.eventId}
                          className={styles.timelineRow}
                          data-testid="memory-event-row"
                        >
                          <span
                            className={`${styles.eventDot} ${
                              event.kind === "deleted"
                                ? styles.eventDotOff : ""
                            }`}
                          />
                          <div className={styles.timelineBody}>
                            <div className={styles.rowHead}>
                              <b>{EVENT_LABELS[event.kind] ?? event.kind}</b>
                              <span className={styles.kindTag}>
                                {memoryKindLabel(event.atomKind)}
                              </span>
                              <span className={styles.meta}>
                                {formatTime(event.createdAt)}
                              </span>
                            </div>
                            <p className={styles.rowText}>{event.text}</p>
                          </div>
                        </article>
                      ))}
                    </div>
                  </section>
                ))}
              </div>
            )
          )}
        </section>
      ) : null}

      {tab === "threads" ? (
        <section className={styles.card}>
          <div className={styles.cardHead}>
            <h3>对话记录</h3>
            <span className={styles.cardHint}>按会话查看你与 PolyOpus 的完整对话。</span>
            <span className={styles.spacer} />
            <input
              className={styles.search}
              type="search"
              aria-label="搜索会话"
              placeholder="搜索会话标题或 ID"
              value={threadQuery}
              onChange={(event) => {
                setThreadQuery(event.target.value);
                setThreadPage(0);
              }}
            />
            <Button
              size="sm"
              variant="outline"
              loading={threadsQuery.isFetching}
              onClick={() => void threadsQuery.refetch()}
            >
              刷新
            </Button>
          </div>
          {threadsQuery.isLoading ? <Loading label="载入对话记录…" /> : (
            pageThreads.length === 0 ? (
              <Empty title="暂无对话记录" hint="开始一次对话后会出现在这里。" />
            ) : (
              <>
                <div className={styles.tableWrap}>
                  <table className={styles.table}>
                    <thead>
                      <tr>
                        <th>会话 ID</th>
                        <th>标题</th>
                        <th>渠道</th>
                        <th>最近活跃</th>
                        <th>创建时间</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {pageThreads.map((thread) => (
                        <tr key={thread.threadId} data-testid="memory-thread-row">
                          <td><code>{thread.threadId}</code></td>
                          <td>{thread.title}</td>
                          <td title="来源由通道/入口记录">—</td>
                          <td>{formatTime(new Date((thread.lastMessageAt || thread.createdAt) * 1000).toISOString())}</td>
                          <td>{formatTime(new Date(thread.createdAt * 1000).toISOString())}</td>
                          <td>
                            <Link
                              className={styles.threadAction}
                              to={`/chat?threadId=${thread.threadId}`}
                              title="打开会话"
                            >
                              <svg viewBox="0 0 24 24" aria-hidden="true">
                                <path d={icons.chat} />
                              </svg>
                            </Link>
                            <button
                              type="button"
                              className={`${styles.threadAction} ${styles.threadDanger}`}
                              title="删除会话"
                              data-testid="memory-thread-delete"
                              onClick={() => setDeletingThread(thread)}
                            >
                              <svg viewBox="0 0 24 24" aria-hidden="true">
                                <path d={icons.trash} />
                              </svg>
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className={styles.pager}>
                  <span>
                    共 {threads.length} 条会话
                  </span>
                  <span className={styles.spacer} />
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={threadPage === 0}
                    onClick={() => setThreadPage((page) => Math.max(0, page - 1))}
                  >
                    上一页
                  </Button>
                  <span>{threadPage + 1} / {threadPageCount}</span>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={threadPage + 1 >= threadPageCount}
                    onClick={() => setThreadPage((page) => Math.min(threadPageCount - 1, page + 1))}
                  >
                    下一页
                  </Button>
                </div>
              </>
            )
          )}
        </section>
      ) : null}

      {tab === "settings" ? (
        <MemorySettingsTab
          agentId={agentId}
          onNotice={(message) => setNotice(message)}
          onError={(message) => setError(message)}
        />
      ) : null}

      <MemoryDrawer
        open={creating}
        atom={null}
        pending={createMemory.isPending}
        onClose={() => setCreating(false)}
        onSubmit={(values) => {
          createMemory.mutate(
            {
              kind: values.kind, text: values.text.trim(),
              agentId: agentId || undefined,
            },
            {
              onSuccess: () => {
                setCreating(false);
                setNotice("已新增记忆");
              },
              onError: (err) => setError(err instanceof Error ? err.message : "新增失败"),
            },
          );
        }}
      />
      <MemoryDrawer
        open={editing !== null}
        atom={editing}
        pending={updateMemory.isPending}
        onClose={() => setEditing(null)}
        onSubmit={(values) => {
          if (!editing) return;
          updateMemory.mutate(
            {
              atomId: editing.id,
              text: values.text.trim(),
              status: values.status,
              reason: "user_edit",
            },
            {
              onSuccess: () => {
                setEditing(null);
                setNotice("已保存记忆");
              },
              onError: (err) => setError(err instanceof Error ? err.message : "保存失败"),
            },
          );
        }}
      />

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) setDeleting(null); }}
        title="删除记忆"
        description={deleting ? deleting.text.slice(0, 120) : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleting(null)}>取消</Button>
            <Button
              variant="danger"
              data-testid="memory-delete-confirm"
              loading={deleteMemory.isPending}
              onClick={() => {
                if (!deleting) return;
                deleteMemory.mutate(deleting.id, {
                  onSuccess: () => {
                    setDeleting(null);
                    setNotice("已删除记忆");
                  },
                  onError: (err) => setError(err instanceof Error ? err.message : "删除失败"),
                });
              }}
            >
              确认删除
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>删除后不再参与检索；该操作会留审计记录。</p>
      </Dialog>

      <Dialog
        open={deletingEmotion !== null}
        onOpenChange={(open) => { if (!open) setDeletingEmotion(null); }}
        title="删除情绪记录"
        description={deletingEmotion?.note.slice(0, 120)}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeletingEmotion(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              data-testid="memory-emotion-delete-confirm"
              loading={deleteEmotion.isPending}
              onClick={() => {
                if (!deletingEmotion) return;
                const entry = deletingEmotion;
                deleteEmotion.mutate(entry.entryId, {
                  onSuccess: () => {
                    setDeletingEmotion(null);
                    setNotice("已删除情绪记录");
                  },
                  onError: (err) => setError(
                    err instanceof Error ? err.message : "删除失败",
                  ),
                });
              }}
            >
              删除
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>只删除这条情绪记录，不影响记忆。</p>
      </Dialog>

      <Dialog
        open={deletingThread !== null}
        onOpenChange={(open) => { if (!open) setDeletingThread(null); }}
        title="删除会话"
        description={deletingThread?.title}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeletingThread(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              data-testid="memory-thread-delete-confirm"
              loading={deleteThread.isPending}
              onClick={() => {
                if (!deletingThread) return;
                const target = deletingThread;
                deleteThread.mutate({ threadId: target.threadId }, {
                  onSuccess: () => {
                    setDeletingThread(null);
                    setNotice("已删除会话");
                  },
                  onError: (err) => setError(
                    err instanceof Error ? err.message : "删除失败",
                  ),
                });
              }}
            >
              删除
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>
          删除后会话从列表隐藏并保留审计；不影响已生成的记忆。
        </p>
      </Dialog>

      <Dialog
        open={rebuildOpen}
        onOpenChange={setRebuildOpen}
        title="重建记忆树？"
        description="按最新生效记忆重新聚类"
        footer={
          <>
            <Button variant="ghost" onClick={() => setRebuildOpen(false)}>
              取消
            </Button>
            <Button
              data-testid="memory-tree-rebuild-confirm"
              loading={rebuildTopics.isPending}
              onClick={runRebuild}
            >
              确认重建
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>
          已有主题会被重新聚类，手动改过的标题和摘要会重置；原子记忆本身不受影响。
        </p>
      </Dialog>

      <Dialog
        open={editingTopic !== null}
        onOpenChange={(open) => { if (!open) setEditingTopic(null); }}
        title="编辑主题"
        description={editingTopic?.topicId}
        footer={
          <>
            <Button variant="ghost" onClick={() => setEditingTopic(null)}>
              取消
            </Button>
            <Button
              data-testid="memory-topic-save"
              loading={updateTopic.isPending}
              disabled={!topicTitle.trim()}
              onClick={saveTopic}
            >
              保存
            </Button>
          </>
        }
      >
        <div className={pageStyles.form}>
          <label className={pageStyles.field}>
            标题 *
            <input
              data-testid="memory-topic-title"
              value={topicTitle}
              maxLength={80}
              onChange={(event) => setTopicTitle(event.target.value)}
            />
          </label>
          <label className={pageStyles.field}>
            摘要
            <textarea
              data-testid="memory-topic-summary"
              rows={4}
              value={topicSummary}
              maxLength={500}
              onChange={(event) => setTopicSummary(event.target.value)}
            />
          </label>
        </div>
      </Dialog>

      <Dialog
        open={deletingTopic !== null}
        onOpenChange={(open) => { if (!open) setDeletingTopic(null); }}
        title="删除主题"
        description={deletingTopic?.title}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeletingTopic(null)}>
              取消
            </Button>
            <Button
              variant="danger"
              data-testid="memory-topic-delete-confirm"
              loading={deleteTopic.isPending}
              onClick={removeTopic}
            >
              删除主题
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>
          只删除主题分组和摘要，不会删除里面的原子记忆。
        </p>
      </Dialog>
    </div>
  );
}

interface MemoryValues {
  kind: MemoryKind;
  text: string;
  status: MemoryStatus;
}

function MemoryDrawer({
  open, atom, pending, onClose, onSubmit,
}: {
  open: boolean;
  atom: MemoryAtom | null;
  pending: boolean;
  onClose: () => void;
  onSubmit: (values: MemoryValues) => void;
}) {
  const [kind, setKind] = useState<MemoryKind>(atom?.kind ?? "preference");
  const [text, setText] = useState(atom?.text ?? "");
  const [status, setStatus] = useState<MemoryStatus>(atom?.status ?? "active");
  useEffect(() => {
    setKind(atom?.kind ?? "preference");
    setText(atom?.text ?? "");
    setStatus(atom?.status ?? "active");
  }, [atom]);

  return (
    <Drawer
      open={open}
      onOpenChange={(next) => { if (!next) onClose(); }}
      title={atom ? "纠错记忆" : "新增记忆"}
      description={atom ? atom.id : "显式写入一条记忆，立即生效"}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>取消</Button>
          <Button
            data-testid="memory-save"
            loading={pending}
            disabled={!text.trim()}
            onClick={() => onSubmit({ kind, text, status })}
          >
            保存
          </Button>
        </>
      }
    >
      <div className={pageStyles.form}>
        <label className={pageStyles.field}>
          类型
          <select value={kind} onChange={(event) => setKind(event.target.value as MemoryKind)}>
            {KINDS.map((value) => (
              <option key={value} value={value}>{memoryKindLabel(value)}</option>
            ))}
          </select>
        </label>
        <label className={pageStyles.field}>
          内容 *
          <textarea
            data-testid="memory-text"
            rows={5}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
        </label>
        {atom ? (
          <label className={pageStyles.field}>
            状态
            <select value={status} onChange={(event) => setStatus(event.target.value as MemoryStatus)}>
              <option value="active">生效中</option>
              <option value="pending_review">待复核</option>
              <option value="retired">已退休</option>
            </select>
          </label>
        ) : null}
      </div>
    </Drawer>
  );
}
