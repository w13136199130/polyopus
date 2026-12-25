import { useEffect, useMemo, useState } from "react";
import {
  Button, Dialog, Toast,
} from "@/components/ui";
import type {
  MemoryAtom, MemoryKind, MemoryStatus, MemoryTopic,
} from "@/lib/api/wire";
import { usePersonalizationMemoryT } from "@/lib/personalizationMemoryI18n";
import {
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
import {
  KINDS, KIND_COLORS, TABS, MemoryDrawer, emptyGrowth,
} from "./MemoryPanelShared";
import type { Tab } from "./MemoryPanelShared";
import { MemoryEmotionTab } from "./MemoryEmotionTab";
import {
  MemoryProfileTab, MemoryStrongTab, MemoryUserFileTab,
} from "./MemoryProfileTabs";
import {
  MemoryEventsTab, MemoryThreadsTab,
} from "./MemoryRecordsTabs";
import {
  MemoryLongTermTab, MemoryOverviewTab, MemorySedimentTab, MemoryTreeTab,
} from "./MemoryStatsTabs";

/** 个性化 · 记忆：Octop 风格的概览 / 沉淀 / 长期 / 画像 / 文件视图。 */
export function MemoryPanel({ agentId }: { agentId?: string } = {}) {
  const ct = usePersonalizationMemoryT();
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
      const day = (event.createdAt ?? "").slice(0, 10) || ct("未知日期");
      const list = groups.get(day) ?? [];
      list.push(event);
      groups.set(day, list);
    }
    return [...groups.entries()];
  }, [events, eventKind, ct]);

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
          cause instanceof Error ? cause.message : ct("操作失败"),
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
        setNotice(ct("已重建 {n} 个主题", { n: data.items.length }));
      },
      onError: (cause) => {
        setRebuildOpen(false);
        setError(cause instanceof Error ? cause.message : ct("重建失败"));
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
          setNotice(ct("已更新主题"));
        },
        onError: (cause) => setError(
          cause instanceof Error ? cause.message : ct("更新失败"),
        ),
      },
    );
  }

  function removeTopic() {
    if (!deletingTopic) return;
    deleteTopic.mutate(deletingTopic.topicId, {
      onSuccess: () => {
        setDeletingTopic(null);
        setNotice(ct("已删除主题，原子记忆仍保留"));
      },
      onError: (cause) => {
        setDeletingTopic(null);
        setError(cause instanceof Error ? cause.message : ct("删除失败"));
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
      <nav className={styles.tabs} aria-label={ct("记忆功能")}>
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
            {ct(label)}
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
        <MemoryOverviewTab
          paused={paused} setTab={setTab} summaryQuery={summaryQuery}
          refresh={refresh} setCreating={setCreating} activeCount={activeCount}
          newLast7Days={newLast7Days} keyTopics={keyTopics} byKind={byKind}
          pendingCount={pendingCount} totalCount={totalCount} recent={recent}
          growth={growth} gradient={gradient} kindTotal={kindTotal}
          retrieval={summaryQuery.data?.retrieval}
        />
      ) : null}

      {tab === "sediment" ? (
        <MemorySedimentTab
          sedimentStatus={sedimentStatus} setSedimentStatus={setSedimentStatus}
          sedimentKind={sedimentKind} setSedimentKind={setSedimentKind}
          memoriesQuery={memoriesQuery} sedimentItems={sedimentItems}
          setCreating={setCreating} items={items} resolveConflict={resolveConflict}
          updateMemory={updateMemory} review={review} setNotice={setNotice}
          setError={setError}
        />
      ) : null}

      {tab === "longterm" ? (
        <MemoryLongTermTab
          agentId={agentId}
          setCreating={setCreating} status={status} setStatus={setStatus}
          kind={kind} setKind={setKind} query={query} setQuery={setQuery}
          memoriesQuery={memoriesQuery} filtered={filtered} items={items}
          setEditing={setEditing} updateMemory={updateMemory} review={review}
          setDeleting={setDeleting}
        />
      ) : null}

      {tab === "tree" ? (
        <MemoryTreeTab
          activeCount={activeCount} rebuildTopics={rebuildTopics}
          setRebuildOpen={setRebuildOpen} topicsQuery={topicsQuery}
          openTopics={openTopics} toggleTopic={toggleTopic}
          openTopicEditor={openTopicEditor} setDeletingTopic={setDeletingTopic}
        />
      ) : null}

      {tab === "profile" ? (
        <MemoryProfileTab activeItems={activeItems} setTab={setTab} />
      ) : null}

      {tab === "strong" ? (
        <MemoryStrongTab setTab={setTab} />
      ) : null}

      {tab === "userfile" ? (
        <MemoryUserFileTab />
      ) : null}

      {tab === "emotion" ? (
        <MemoryEmotionTab
          agentId={agentId} emotionMood={emotionMood}
          setEmotionMood={setEmotionMood} emotionNote={emotionNote}
          setEmotionNote={setEmotionNote} createEmotion={createEmotion}
          emotionsQuery={emotionsQuery} emotions={emotions}
          setDeletingEmotion={setDeletingEmotion} setNotice={setNotice}
          setError={setError}
        />
      ) : null}

      {tab === "care" ? (
        <ProactiveCareTab
          agentId={agentId}
          onNotice={(message) => setNotice(message)}
          onError={(message) => setError(message)}
        />
      ) : null}

      {tab === "events" ? (
        <MemoryEventsTab
          eventKind={eventKind} setEventKind={setEventKind}
          eventsQuery={eventsQuery} eventGroups={eventGroups}
        />
      ) : null}

      {tab === "threads" ? (
        <MemoryThreadsTab
          threadQuery={threadQuery} setThreadQuery={setThreadQuery}
          setThreadPage={setThreadPage} threadsQuery={threadsQuery}
          threads={threads} pageThreads={pageThreads} threadPage={threadPage}
          threadPageCount={threadPageCount} setDeletingThread={setDeletingThread}
        />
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
                setNotice(ct("已新增记忆"));
              },
              onError: (err) => setError(
                err instanceof Error ? err.message : ct("新增失败"),
              ),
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
                setNotice(ct("已保存记忆"));
              },
              onError: (err) => setError(
                err instanceof Error ? err.message : ct("保存失败"),
              ),
            },
          );
        }}
      />

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) setDeleting(null); }}
        title={ct("删除记忆")}
        description={deleting ? deleting.text.slice(0, 120) : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleting(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              data-testid="memory-delete-confirm"
              loading={deleteMemory.isPending}
              onClick={() => {
                if (!deleting) return;
                deleteMemory.mutate(deleting.id, {
                  onSuccess: () => {
                    setDeleting(null);
                    setNotice(ct("已删除记忆"));
                  },
                  onError: (err) => setError(
                    err instanceof Error ? err.message : ct("删除失败"),
                  ),
                });
              }}
            >
              {ct("确认删除")}
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>
          {ct("删除后不再参与检索；该操作会留审计记录。")}
        </p>
      </Dialog>

      <Dialog
        open={deletingEmotion !== null}
        onOpenChange={(open) => { if (!open) setDeletingEmotion(null); }}
        title={ct("删除情绪记录")}
        description={deletingEmotion?.note.slice(0, 120)}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeletingEmotion(null)}>
              {ct("取消")}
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
                    setNotice(ct("已删除情绪记录"));
                  },
                  onError: (err) => setError(
                    err instanceof Error ? err.message : ct("删除失败"),
                  ),
                });
              }}
            >
              {ct("删除")}
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>
          {ct("只删除这条情绪记录，不影响记忆。")}
        </p>
      </Dialog>

      <Dialog
        open={deletingThread !== null}
        onOpenChange={(open) => { if (!open) setDeletingThread(null); }}
        title={ct("删除会话")}
        description={deletingThread?.title}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeletingThread(null)}>
              {ct("取消")}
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
                    setNotice(ct("已删除会话"));
                  },
                  onError: (err) => setError(
                    err instanceof Error ? err.message : ct("删除失败"),
                  ),
                });
              }}
            >
              {ct("删除")}
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>
          {ct("删除后会话从列表隐藏并保留审计；不影响已生成的记忆。")}
        </p>
      </Dialog>

      <Dialog
        open={rebuildOpen}
        onOpenChange={setRebuildOpen}
        title={ct("重建记忆树？")}
        description={ct("按最新生效记忆重新聚类")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setRebuildOpen(false)}>
              {ct("取消")}
            </Button>
            <Button
              data-testid="memory-tree-rebuild-confirm"
              loading={rebuildTopics.isPending}
              onClick={runRebuild}
            >
              {ct("确认重建")}
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>
          {ct("已有主题会被重新聚类，手动改过的标题和摘要会重置；原子记忆本身不受影响。")}
        </p>
      </Dialog>

      <Dialog
        open={editingTopic !== null}
        onOpenChange={(open) => { if (!open) setEditingTopic(null); }}
        title={ct("编辑主题")}
        description={editingTopic?.topicId}
        footer={
          <>
            <Button variant="ghost" onClick={() => setEditingTopic(null)}>
              {ct("取消")}
            </Button>
            <Button
              data-testid="memory-topic-save"
              loading={updateTopic.isPending}
              disabled={!topicTitle.trim()}
              onClick={saveTopic}
            >
              {ct("保存")}
            </Button>
          </>
        }
      >
        <div className={pageStyles.form}>
          <label className={pageStyles.field}>
            {ct("标题 *")}
            <input
              data-testid="memory-topic-title"
              value={topicTitle}
              maxLength={80}
              onChange={(event) => setTopicTitle(event.target.value)}
            />
          </label>
          <label className={pageStyles.field}>
            {ct("摘要")}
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
        title={ct("删除主题")}
        description={deletingTopic?.title}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeletingTopic(null)}>
              {ct("取消")}
            </Button>
            <Button
              variant="danger"
              data-testid="memory-topic-delete-confirm"
              loading={deleteTopic.isPending}
              onClick={removeTopic}
            >
              {ct("删除主题")}
            </Button>
          </>
        }
      >
        <p className={pageStyles.dialogNote}>
          {ct("只删除主题分组和摘要，不会删除里面的原子记忆。")}
        </p>
      </Dialog>
    </div>
  );
}
