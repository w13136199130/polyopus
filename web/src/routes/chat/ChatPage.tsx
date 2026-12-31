/**
 * Chat page (prototype `#/chat`): session rail + header + message column +
 * composer + Dock. Also owns session actions (rename/pin/branch/delete) and
 * the per-session composer settings (model/KB/connector/sub-agent/approval).
 *
 * URL is the source of truth for the open thread (`?threadId=`), so reload,
 * share links and branch navigation all restore the same view.
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { Button, ErrorState, PageLoading, useToast } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { useAgents } from "@/features/agents/api";
import { useSubagents } from "@/features/subagents/api";
import { useAdminSettings } from "@/features/settings/api";
import { useCreateTicket } from "@/features/tasks/api";
import { useTeams } from "@/features/teams/api";
import { useKnowledgeBases } from "@/features/knowledge/api";
import { useConnectorInstances } from "@/features/connectors/api";
import {
  effectiveConnectorIds,
  toggleConnectorSelection,
} from "@/features/connectors/selection";
import {
  useBranchThread,
  useBulkThreadAction,
  useCompactThread,
  useCreateThread,
  useDeleteThread,
  useMessages,
  useModels,
  useSlashCommands,
  useTextAssist,
  useThreadContext,
  useThreadTrace,
  useThreads,
  useUpdateThread,
  useUpgradeThreadAgentVersion,
  useWorkspaceTree,
  type BulkThreadAction,
} from "@/features/chat/api";
import { useLocale, useT } from "@/lib/i18n";
import { useChatT } from "@/lib/chatI18n";
import {
  pendingApprovalsForTurn,
  useAnswerAttention,
  useAttentions,
} from "@/lib/api/hooks";
import type { Thread, ThreadSettings } from "@/lib/api/wire";
import { threads as threadsApi } from "@/lib/api/endpoints";
import { useChatStream } from "@/features/chat/useChatStream";
import type { Citation } from "@/features/chat/message-trace";
import { quotaMessage } from "@/features/usage/quotaMessage";
import { ChatHeader } from "@/features/chat/components/ChatHeader";
import {
  ChatViewTabs,
  type ChatView,
} from "@/features/chat/components/ChatViewTabs";
import { BranchContextNotice } from "@/features/chat/components/BranchContextNotice";
import { CitationSourceDrawer } from "@/features/chat/components/CitationSourceDrawer";
import { ContextBudgetDialog } from "@/features/chat/components/ContextBudgetDialog";
import {
  Composer,
  type TextAssistAction,
} from "@/features/chat/components/Composer";
import { Dock } from "@/features/chat/components/Dock";
import { TraceExplorer } from "@/features/chat/components/TraceExplorer";
import { MessageList } from "@/features/chat/components/MessageList";
import { PlanCard } from "@/features/plans/PlanCard";
import { OrchestrationControls } from "@/features/plans/OrchestrationControls";
import { RunPanel } from "@/features/runs/RunPanel";
import { ThreadManageDialog } from "@/features/chat/components/ThreadManageDialog";
import { ThreadRail } from "@/features/chat/components/ThreadRail";
import { WorkspacePage } from "@/routes/workspace/WorkspacePage";
import {
  DOCK_DEFAULT,
  DOCK_MIN,
  RAIL_DEFAULT,
  RAIL_MIN,
  WORKSPACE_DEFAULT,
  WORKSPACE_MIN,
} from "./chatPageLayout";
import { useChatPageLayout } from "./useChatPageLayout";
import { useChatSteerQueue } from "./useChatSteerQueue";
import { useChatTurnActions } from "./useChatTurnActions";
import {
  ChatColumnBottomNotices,
  ChatColumnTopNotices,
} from "./ChatPageNotices";
import {
  DeleteThreadDialog,
  RenameThreadDialog,
  SessionsDrawer,
  ShareThreadDrawer,
} from "./ChatPageOverlays";
import styles from "./ChatPage.module.css";

export function ChatPage() {
  const tr = useT();
  const ct = useChatT();
  const { user, maxUploadMb } = useSession();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const { threadId: pathThreadId } = useParams();
  const createTicket = useCreateTicket();
  const threadId = params.get("threadId") ?? pathThreadId ?? null;

  const threadsQuery = useThreads();
  const activeThread = (threadsQuery.data?.items ?? []).find(
    (thread) => thread.threadId === threadId,
  );
  const threadReadOnly = Boolean(activeThread?.readOnly);
  const activeMode = activeThread?.settings?.mode;
  const mode: "act" | "ask" | "plan" = activeMode ?? "act";
  const agentsQuery = useAgents();
  const defaultAgentId = useMemo(() => {
    const candidate = user?.defaultAgentId;
    if (!candidate) return "";
    return (agentsQuery.data?.items ?? []).some(
      (agent) => agent.agentId === candidate && agent.status === "published",
    ) ? candidate : "";
  }, [agentsQuery.data, user?.defaultAgentId]);
  const draftAgent = params.get("agent") ?? (threadId ? "" : defaultAgentId);
  const teamsQuery = useTeams();
  const createThread = useCreateThread();
  const updateThread = useUpdateThread();
  const deleteThread = useDeleteThread();
  const bulkThreadAction = useBulkThreadAction();
  const branchThread = useBranchThread();
  const upgradeThreadAgentVersion = useUpgradeThreadAgentVersion();
  const messagesQuery = useMessages(threadId);
  const attentionsQuery = useAttentions();
  const answerMutation = useAnswerAttention();
  const modelsQuery = useModels();
  const kbsQuery = useKnowledgeBases();
  const connectorsQuery = useConnectorInstances();
  const locale = useLocale();
  const slashCommandsQuery = useSlashCommands(locale);
  const textAssistMutation = useTextAssist();
  const compactThread = useCompactThread();

  const [restored, setRestored] = useState<string | null>(null);
  const [pendingSend, setPendingSend] = useState<{
    content: string; attachmentIds?: string[];
  } | null>(null);
  const [pendingMode, setPendingMode] = useState<"act" | "ask" | "plan">("act");
  const toast = useToast();
  function notify(message: string) {
    if (/失败|不支持|未配置|不能|无法|请先|fail|error|unable|cannot|not configured|please/i.test(message)) toast.warning(message);
    else toast.success(message);
  }
  const [showScroll, setShowScroll] = useState(false);
  const queryClient = useQueryClient();
  const [traceOpen, setTraceOpen] = useState(false);
  const [chatView, setChatView] = useState<ChatView>("chat");
  const [contextOpen, setContextOpen] = useState(false);
  /** Citation chip clicked in the transcript: its source is opened. */
  const [openCitation, setOpenCitation] = useState<Citation | null>(null);
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);
  const [requestedPreview, setRequestedPreview] = useState<{
    path: string; key: number;
  } | null>(null);
  const [renameTarget, setRenameTarget] = useState<Thread | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<Thread | null>(null);
  const [shareTarget, setShareTarget] = useState<Thread | null>(null);

  useEffect(() => {
    setChatView("chat");
  }, [threadId]);

  const onRollback = useCallback((content: string) => setRestored(content), []);
  const onSendError = useCallback((error: unknown) => {
    const text = quotaMessage(error)
      ?? (error instanceof Error ? error.message : null)
      ?? ct("发送失败，请稍后重试");
    toast.error(text);
  }, [toast, ct]);
  const { store, send, trackTurn, retry, transport } = useChatStream(threadId, onRollback, onSendError);
  const snapshot = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const {
    rootRef,
    activityOpen, setActivityOpen, activityVisible, activityAvailable,
    dockOpen, setDockOpen,
    dockWidth, setDockWidth, dockResizing,
    railOpen, setRailOpen,
    railWidth, setRailWidth, railResizing,
    workspaceOpen, setWorkspaceOpen,
    workspaceWidth, setWorkspaceWidth, workspaceResizing,
    dockTab, setDockTab,
    dockMaxWidth, railMaxWidth, workspaceMaxWidth,
    beginDockResize, beginRailResize, beginWorkspaceResize,
  } = useChatPageLayout();
  const scrollRef = useRef<HTMLDivElement | null>(null);
  // Just-created thread that has not sent anything yet; covers the window
  // before the threads list refetches (rapid 新建 clicks must not pile up).
  const draftThreadRef = useRef<{ threadId: string; agentId: string | null } | null>(null);
  const canWrite = useCan("chat:write");
  const newRequested = params.get("new") === "1";
  const canReadSettings = useCan("settings:read");
  const settingsQuery = useAdminSettings();

  useEffect(() => {
    if (!newRequested || !canWrite) return;
    const next = new URLSearchParams(params);
    next.delete("new");
    setParams(next, { replace: true });
    createThread.mutate(
      { title: tr("page.chat.newThread"), agentId: null },
      { onSuccess: (thread) => setParams({ threadId: thread.threadId }) },
    );
  }, [newRequested, canWrite, params, setParams, createThread, tr]);
  const activeModels = modelsQuery.data?.items ?? [];
  const modelSource = modelsQuery.data?.source;
  const simulated = modelSource === "fake";
  const modelLabel = modelSource === "fake"
    ? ct("FakeModel（模拟输出）")
    : modelSource !== "none"
      ? (modelsQuery.data?.defaultModel || (canReadSettings
        && settingsQuery.data?.modelName) || "")
      : canReadSettings && settingsQuery.data
        ? (settingsQuery.data.modelName ?? "")
        : "";
  // P2-01: a missing provider or a malformed env provider is unusable;
  // FakeModel is only available through the explicit dev/test switch.
  const modelUnavailable =
    modelSource === "none"
    || (modelSource === "env"
      && !modelsQuery.data?.items.some((model) => model.configured));

  // The transcript decorates messages with tool steps/citations, and the
  // Dock reuses the same tail; one poller for both.
  const traceQuery = useThreadTrace(threadId, threadId !== null);
  const chatUsage = useMemo(() => {
    let input = 0;
    let output = 0;
    let cached = 0;
    let costMicros = 0;
    for (const event of traceQuery.data?.items ?? []) {
      if (event.type !== "usage.recorded") continue;
      const payload = event.payload;
      input += Number(payload.input_tokens ?? 0) || 0;
      output += Number(payload.output_tokens ?? 0) || 0;
      cached += Number(payload.cached_tokens ?? 0) || 0;
      costMicros += Number(payload.cost_micros ?? 0) || 0;
    }
    return { input, output, cached, costMicros };
  }, [traceQuery.data]);

  const composerBusy =
    snapshot.status === "optimistic" || snapshot.status === "streaming";
  const latestTurnId = [...(messagesQuery.data?.items ?? [])]
    .reverse()
    .find((message) => message.turnId)?.turnId ?? null;
  const contextUsageQuery = useThreadContext(
    threadId, Boolean(threadId), 15_000, snapshot.turnId ?? latestTurnId,
  );
  const activeSteerTurnId = snapshot.turnId ?? latestTurnId;
  const { enqueue, handleQueue, handleRemoveQueued, composerQueued } =
    useChatSteerQueue({
      threadId,
      activeSteerTurnId,
      status: snapshot.status,
      modelUnavailable,
      threadReadOnly,
      mode,
      send,
      transport,
      setRestored,
    });
  const {
    handleStop,
    handleRegenerate,
    handleRetryStep,
    handleEditMessage,
    handleBranchMessage,
    handleFollowUp,
  } = useChatTurnActions({
    threadId,
    turnId: snapshot.turnId,
    messages: messagesQuery.data?.items,
    trackTurn,
    store,
    refetchMessages: messagesQuery.refetch,
    onSelectThread: (id) => setParams({ threadId: id }),
    onOpenTrace: () => setTraceOpen(true),
  });

  // autoscroll while streaming (follow when near the bottom)
  useEffect(() => {
    const node = scrollRef.current;
    if (!node) return;
    const nearBottom = node.scrollHeight - node.scrollTop - node.clientHeight < 160;
    if (nearBottom) node.scrollTop = node.scrollHeight;
  }, [messagesQuery.data, snapshot.text, snapshot.status]);

  // prototype: the "回到底部" pill only shows when the reader scrolled away
  const updateScrollHint = useCallback(() => {
    const node = scrollRef.current;
    if (!node) {
      setShowScroll(false);
      return;
    }
    setShowScroll(
      node.scrollHeight - node.scrollTop - node.clientHeight > 240,
    );
  }, []);

  useEffect(() => {
    updateScrollHint();
  }, [messagesQuery.data, snapshot.text, updateScrollHint]);  // `/new`-style send from the welcome state: create, then flush the draft.
  useEffect(() => {
    if (!threadId || !pendingSend) return;
    const payload = pendingSend;
    setPendingSend(null);
    void send(payload.content, pendingMode, payload.attachmentIds).then((ok) => {
      if (!ok) setRestored(payload.content);
    });
  }, [threadId, pendingSend, send, pendingMode]);

  const activeAgent = (agentsQuery.data?.items ?? []).find(
    (agent) => agent.agentId === activeThread?.agentId,
  );
  const workspaceAgentId = activeThread?.agentId ?? draftAgent ?? null;
  const workspaceScope = workspaceAgentId ? `agent:${workspaceAgentId}` : "user";
  const workspaceLabel = activeAgent?.name
    ?? (workspaceAgentId ? ct("专家工作区") : ct("我的文件"));
  const workspaceQuery = useWorkspaceTree(workspaceScope, Boolean(threadId));

  // Files written during this turn may land after the initial tree fetch;
  // refresh when the user opens a file tab instead of showing a stale tree.
  useEffect(() => {
    if (!dockOpen) return;
    if (dockTab === "workspace") void workspaceQuery.refetch();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dockOpen, dockTab, workspaceScope]);

  const session: ThreadSettings = activeThread?.settings ?? {};
  const selectedModel = session.model
    && activeModels.some((model) => model.name === session.model)
    ? session.model
    : "";
  const kbIds = session.kbIds ?? [];
  const connectors = connectorsQuery.data?.items ?? [];
  const connectorIds = effectiveConnectorIds(
    connectors, session.connectorIds,
  );
  const subagentIds = session.subagentIds ?? [];
  const approvalPolicy = session.approvalPolicy ?? "ask";
  const taskCards = session.ticketCards ?? {};

  function selectDraftAgent(agentId: string) {
    const next = new URLSearchParams(params);
    if (agentId) next.set("agent", agentId);
    else next.delete("agent");
    setParams(next, { replace: true });
  }

  async function createTaskFromTurn(turnId: string, title: string, content: string) {
    const ticket = await createTicket.mutateAsync({ title, content });
    patchSession({
      ticketCards: { ...(session.ticketCards ?? {}), [turnId]: ticket.ticketId },
    });
    toast.success(ct("已创建任务 {id}", { id: ticket.ticketId }));
  }

  function handleCreate(agentId: string | null) {
    const target = agentId ?? (draftAgent || defaultAgentId || null);
    // A conversation with no messages is still a draft: 新建 keeps it instead
    // of piling up empty "新对话" rows. Once anything was sent, 新建 makes a
    // fresh one.
    const active = (threadsQuery.data?.items ?? []).find(
      (thread) => thread.threadId === threadId,
    );
    const messages = messagesQuery.data?.items ?? [];
    const sentSomething = messages.length > 0
      || Boolean(active?.lastMessageAt)
      || Boolean(active?.preview)
      || snapshot.status !== "idle"
      || Boolean(snapshot.text)
      || Boolean(snapshot.pendingUser);
    const draft = draftThreadRef.current;
    const alreadyDraft = Boolean(threadId)
      && !sentSomething
      && (active
        ? (active.agentId ?? null) === target
        : draft?.threadId === threadId && draft.agentId === target);
    if (alreadyDraft) {
      toast.info(tr("page.chat.emptyReuse"));
      return;
    }
    createThread.mutate(
      { title: tr("page.chat.newThread"), agentId: target },
      {
        onSuccess: (thread) => {
          draftThreadRef.current = { threadId: thread.threadId, agentId: target };
          setParams({ threadId: thread.threadId });
        },
      },
    );
  }

  async function handleSend(
    content: string,
    overrideMode?: "act" | "ask" | "plan",
    attachmentIds?: string[],
  ) {
    if (threadReadOnly) {
      toast.warning(ct("共享会话为只读，不能发送消息。"));
      return;
    }
    if (modelUnavailable) {
      toast.warning(ct("尚未配置可用模型，请先在管理端配置 provider 或环境变量。"));
      return;
    }
    if (threadId && composerBusy) {
      // prototype: sending while a turn runs queues the text instead of
      // racing a second turn; the next send flushes after turn.finished.
      enqueue(content, attachmentIds);
      return;
    }
    if (!threadId) {
      setPendingSend({ content, attachmentIds });
      setPendingMode(overrideMode ?? mode);
      createThread.mutate(
        { title: content.slice(0, 24) || tr("page.chat.newThread"), agentId: draftAgent || null },
        {
          onSuccess: (thread) => setParams({ threadId: thread.threadId }),
          onError: () => {
            setPendingSend(null);
            setRestored(content);
            toast.error(ct("会话创建失败，草稿已保留。"));
          },
        },
      );
      return;
    }
    const ok = await send(content, overrideMode ?? mode, attachmentIds);
    if (!ok) setRestored(content); // withdrawn: restore the input
  }

  /** Patch the session object; requires an open thread. */
  function patchSession(patch: Partial<ThreadSettings>) {
    if (!threadId) {
      toast.warning(ct("先新建会话，再选择模型、知识库或连接器。"));
      return;
    }
    if (threadReadOnly) {
      toast.warning(ct("共享会话为只读，不能修改会话设置。"));
      return;
    }
    updateThread.mutate({ threadId, settings: { ...session, ...patch } });
  }

  function openDockTab(tab: "files" | "workspace" | "terminal") {
    setWorkspaceOpen(false);
    setActivityOpen(false);
    setDockTab(tab);
    setDockOpen(true);
  }

  function toggleIn(key: "kbIds" | "connectorIds" | "subagentIds", id: string) {
    const list = (session[key] ?? []) as string[];
    const next = list.includes(id) ? list.filter((item) => item !== id) : [...list, id];
    patchSession({ [key]: next });
  }

  function toggleConnector(id: string) {
    patchSession({
      connectorIds: toggleConnectorSelection(
        connectors, session.connectorIds, id,
      ),
    });
  }

  function handleShare(thread: Thread) {
    setShareTarget(thread);
  }

  function openRename(thread: Thread) {
    setRenameTarget(thread);
    setRenameValue(thread.title || "");
  }

  function saveRename() {
    if (!renameTarget) return;
    const title = renameValue.trim();
    if (!title) return;
    updateThread.mutate(
      { threadId: renameTarget.threadId, title },
      {
        onSuccess: () => {
          setRenameTarget(null);
          toast.success(ct("会话已重命名。"));
        },
        onError: () => toast.error(ct("重命名失败，请重试。")),
      },
    );
  }

  function togglePin(thread: Thread) {
    updateThread.mutate(
      { threadId: thread.threadId, pinned: !thread.pinned },
      {
        onSuccess: () =>
          toast.success(thread.pinned ? ct("已取消置顶。") : ct("已置顶该会话。")),
        onError: () => toast.error(ct("操作失败，请重试。")),
      },
    );
  }

  function handleBranch(thread: Thread) {
    branchThread.mutate(thread.threadId, {
      onSuccess: (clone) => {
        setParams({ threadId: clone.threadId });
        toast.success(ct("已从当前会话创建分支。"));
      },
      onError: () => toast.error(ct("创建分支失败，请重试。")),
    });
  }

  function handleUpgrade(thread: Thread) {
    upgradeThreadAgentVersion.mutate(thread.threadId, {
      onSuccess: (updated) => {
        if (updated.agentVersionId === thread.agentVersionId) {
          toast.info(ct("会话已是最新版本。旧消息继续使用原版本。"));
        } else {
          toast.success(ct("会话已升级到最新版本，后续消息将使用新版本。"));
        }
      },
      onError: (error) => toast.error(
        error instanceof Error && error.message
          ? error.message
          : ct("升级失败，请稍后重试。"),
      ),
    });
  }

  function confirmDelete(compact: boolean) {
    if (!deleteTarget) return;
    const target = deleteTarget;
    deleteThread.mutate({ threadId: target.threadId, compact }, {
      onSuccess: () => {
        setDeleteTarget(null);
        if (threadId === target.threadId) setParams({});
        toast.success(compact ? ct("会话已删除并整理。") : ct("会话已删除。"));
      },
      onError: () => toast.error(ct("删除失败，请重试。")),
    });
  }

  async function handleBulkThreadAction(
    action: BulkThreadAction,
    targets: Thread[],
    options?: { compact?: boolean },
  ) {
    const ids = targets.map((thread) => thread.threadId);
    try {
      const result = await bulkThreadAction.mutateAsync({
        action,
        threadIds: ids,
        ...(options?.compact ? { compact: true } : {}),
      });
      const affected = new Set(result.affected);
      if (
        threadId
        && affected.has(threadId)
        && (action === "delete" || action === "archive")
      ) {
        setParams({});
      }
      const failed = result.failed?.length ?? 0;
      if (failed > 0) {
        toast.warning(ct("已处理 {n} 个会话，{failed} 个失败或不存在。", { n: result.affected.length, failed }));
      } else if (action === "archive") {
        toast.success(ct("已归档 {n} 个会话。", { n: result.affected.length }));
      } else if (action === "unarchive") {
        toast.success(ct("已恢复 {n} 个会话。", { n: result.affected.length }));
      } else {
        toast.success(ct("已删除 {n} 个会话。", { n: result.affected.length }));
      }
    } catch (error) {
      toast.error(error instanceof Error ? error.message : ct("批量操作失败，请稍后重试。"));
      throw error;
    }
  }

  /**
   * Server-side export (G-CHAT-04): the download is built from the stored
   * thread, so it carries every tool call and citation with secrets
   * redacted there — not just the text the browser happens to hold.
   */
  async function exportTranscript(format: "markdown" | "json" = "markdown") {
    if (!threadId) {
      toast.info(ct("当前会话还没有消息可导出。"));
      return;
    }
    try {
      const file = await threadsApi.exportTranscript(threadId, format);
      const blob = new Blob([file.body], {
        type: format === "json"
          ? "application/json;charset=utf-8"
          : "text/markdown;charset=utf-8",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = file.filename;
      anchor.click();
      URL.revokeObjectURL(url);
      toast.success(ct("已导出 {filename}", { filename: file.filename }));
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : ct("导出失败，请稍后重试"),
      );
    }
  }

  async function assistText(text: string, action: TextAssistAction) {
    const result = await textAssistMutation.mutateAsync({ text, action, locale });
    return result.text;
  }

  function compactFromComposer() {
    if (!threadId) {
      notify(ct("先进入一个会话再压缩上下文。"));
      return;
    }
    compactThread.mutate({ threadId, strategy: "compress" }, {
      onSuccess: (result) => {
        if (result.strategy === "none") {
          notify(ct("当前上下文未超过阈值，无需压缩。"));
          return;
        }
        notify(
          ct("已压缩上下文：{before} → {after} tokens", {
            before: result.beforeTokens, after: result.afterTokens,
          }) + (result.probesPassed ? "" : ct("（摘要探针失败，已使用占位摘要）")),
        );
      },
      onError: (error) => notify(
        ct("上下文压缩失败：{error}", {
          error: error instanceof Error ? error.message : ct("请稍后重试"),
        }),
      ),
    });
  }

  function newThreadFromComposer() {
    handleCreate(activeThread?.agentId ?? null);
  }

  const approvals = pendingApprovalsForTurn(
    attentionsQuery.data?.items, snapshot.turnId,
  );
  const publishedAgents = (agentsQuery.data?.items ?? []).filter(
    (agent) =>
      agent.status === "published"
      && agent.agentId !== activeThread?.agentId,
  );
  const subagentOwnerId = activeThread?.agentId ?? (draftAgent || null);
  const subagentsQuery = useSubagents(subagentOwnerId);
  const expertSubagents = subagentsQuery.data?.items ?? [];

  // CHAT-016: opening a conversation clears its unread badge (idempotent).
  useEffect(() => {
    if (!threadId || !activeThread) return;
    if ((activeThread.unreadCount ?? 0) <= 0) return;
    void threadsApi.markRead(threadId).then(() => {
      void queryClient.invalidateQueries({ queryKey: ["threads"] });
    }).catch(() => undefined);
  }, [threadId, activeThread, queryClient]);

  const inTraceView = Boolean(threadId) && chatView === "trace";

  return (
    <div className={styles.root} ref={rootRef}>
      {railOpen ? (
        <ThreadRail
          width={railWidth}
          threads={threadsQuery.data?.items}
          loading={threadsQuery.isLoading}
          activeId={threadId}
          error={threadsQuery.isError}
          agents={agentsQuery.data?.items ?? []}
          teams={teamsQuery.data?.items ?? []}
          teamsLoading={teamsQuery.isLoading}
          selectedAgentId={draftAgent}
          onSelectAgent={selectDraftAgent}
          onSelect={(id) => setParams({ threadId: id })}
          onCreate={handleCreate}
          onOpenTeam={() => navigate("/agents?tab=team")}
          onManage={() => setManageOpen(true)}
          onRetry={() => void threadsQuery.refetch()}
          onRename={openRename}
          onPin={togglePin}
          onBranch={handleBranch}
          onDelete={setDeleteTarget}
          onUpgrade={handleUpgrade}
        />
      ) : null}

      {railOpen ? (
        <div
          role="separator"
          aria-label={ct("调整会话列表宽度")}
          aria-orientation="vertical"
          aria-valuemin={RAIL_MIN}
          aria-valuemax={railMaxWidth}
          aria-valuenow={Math.round(railWidth)}
          tabIndex={0}
          className={`${styles.railResizer} ${railResizing ? styles.railResizing : ""}`}
          onPointerDown={beginRailResize}
          onDoubleClick={() => setRailWidth(RAIL_DEFAULT)}
          onKeyDown={(event) => {
            if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
            event.preventDefault();
            const delta = event.key === "ArrowLeft" ? -16 : 16;
            setRailWidth((current) => Math.max(
              RAIL_MIN,
              Math.min(railMaxWidth, current + delta),
            ));
          }}
        />
      ) : null}

      <section className={styles.main}>
        <div className={styles.bodyRow}>
          <div className={styles.chatPane}>
            <ChatHeader
              thread={activeThread}
              agent={activeAgent}
              modelLabel={selectedModel || modelLabel}
              mode={mode === "ask" ? "Ask" : mode === "plan" ? "Plan" : "Act"}
              activityOpen={activityOpen}
              activityAvailable={activityAvailable}
              onToggleActivity={() => {
                const open = !activityOpen || dockOpen;
                if (open) {
                  setWorkspaceOpen(false);
                  setDockOpen(false);
                }
                setActivityOpen(open);
              }}
              dockOpen={dockOpen}
              onToggleDock={() => {
                if (!dockOpen) {
                  setWorkspaceOpen(false);
                  setActivityOpen(false);
                }
                setDockOpen(!dockOpen);
              }}
              railOpen={railOpen}
              onToggleRail={() => setRailOpen((open) => !open)}
              compact={workspaceOpen}
              onShare={handleShare}
              onExport={(_thread, format) => void exportTranscript(format)}
              onRename={openRename}
              onPin={togglePin}
              onBranch={handleBranch}
              onDelete={setDeleteTarget}
              onUpgrade={handleUpgrade}
              onOpenSessions={() => setSessionsOpen(true)}
              onOpenContext={() => setContextOpen(true)}
              contextUsage={contextUsageQuery.data ?? null}
            />
            <div className={styles.chatCol}>
              {threadId ? (
                <ChatViewTabs
                  view={chatView}
                  onViewChange={setChatView}
                  onOpenContext={() => setContextOpen(true)}
                  onOpenFiles={() => openDockTab("files")}
                  onOpenWorkspace={() => openDockTab("workspace")}
                  onOpenTerminal={() => openDockTab("terminal")}
                  onOpenFullTrace={() => setTraceOpen(true)}
                />
              ) : null}
              <ChatColumnTopNotices
                reconnecting={snapshot.connection === "reconnecting"}
                threadReadOnly={threadReadOnly}
                canWrite={canWrite}
                streamStatus={snapshot.status}
                streamError={snapshot.error}
                onRetryStream={retry}
              />
              {threadId ? (
                <BranchContextNotice branchMeta={activeThread?.branchMeta} />
              ) : null}

              {inTraceView ? (
                <TraceExplorer
                  open
                  inline
                  onOpenChange={() => setChatView("chat")}
                  threadTitle={activeThread?.title}
                  trace={traceQuery.data?.items}
                  loading={traceQuery.isLoading}
                />
              ) : null}

              {!inTraceView && threadId && messagesQuery.isLoading ? (
                <PageLoading label={ct("载入消息…")} />
              ) : !inTraceView && threadId && messagesQuery.isError ? (
                <div className={styles.chatError}>
                  <ErrorState
                    message={ct("消息加载失败；重试不会丢失当前草稿")}
                    onRetry={() => void messagesQuery.refetch()}
                  />
                  <Button size="sm" variant="secondary" onClick={() => handleCreate(null)}>
                    {tr("page.chat.newConversation")}
                  </Button>
                </div>
              ) : !inTraceView ? (
                <MessageList
                  messages={threadId ? messagesQuery.data?.items : undefined}
                  snapshot={snapshot}
                  onScrollRef={(node) => {
                    scrollRef.current = node;
                    if (node) {
                      node.onscroll = updateScrollHint;
                      updateScrollHint();
                    }
                  }}
                  onQuickPrompt={(prompt) => void handleSend(prompt)}
                  trace={traceQuery.data?.items}
                  workspaceScope={workspaceScope}
                  onPreviewFile={(path) => {
                    setDockOpen(true);
                    setActivityOpen(false);
                    setDockTab("workspace");
                    setRequestedPreview({ path, key: Date.now() });
                  }}
                  agentName={activeAgent?.name}
                  onFollowUp={handleFollowUp}
                  onNotice={notify}
                  readOnly={threadReadOnly}
                  onRegenerate={threadReadOnly ? undefined : handleRegenerate}
                  onContinue={threadReadOnly ? undefined : () => {
                    void handleSend(ct("请从刚才截断处继续输出，不要重复已生成的内容。"));
                  }}
                  onRetryStep={handleRetryStep}
                  onOpenCitation={setOpenCitation}
                  onBranch={threadReadOnly ? undefined : handleBranchMessage}
                  onEditMessage={threadReadOnly ? undefined : handleEditMessage}
                  turnActive={composerBusy || snapshot.status === "waiting_approval"}
                  latestTurnId={latestTurnId}
                  approvals={approvals}
                  approvalBusy={answerMutation.isPending}
                  onModeAction={threadReadOnly ? undefined : (action, payload) => {
                    if (action === "skip_ask") {
                      patchSession({ mode: "act" });
                      void handleSend(ct("跳过澄清，按你的理解直接执行。"), "act");
                    } else if (action === "answer_ask") {
                      if (payload?.trim()) void handleSend(payload, "ask");
                    } else if (action === "create_ticket") {
                      const plan = payload?.trim() ?? "";
                      const title = plan.split("\n").map((line) => line.trim())
                        .find(Boolean)?.replace(/^#+\s*/, "").slice(0, 80)
                        || ct("执行计划");
                      createTicket.mutate({ title, content: plan }, {
                        onSuccess: (ticket) => {
                          toast.success(ct("已创建任务 {id}", { id: ticket.ticketId }));
                          navigate(`/tasks?ticketId=${encodeURIComponent(ticket.ticketId)}`);
                        },
                        onError: () => toast.error(ct("创建任务失败，请重试。")),
                      });
                    }
                  }}
                  onApprovalAnswer={threadReadOnly ? undefined : (attentionId, decision) =>
                    answerMutation.mutate({ attentionId, decision })}
                  taskCards={taskCards}
                  dismissedTaskTurns={session.dismissedTaskTurns ?? []}
                  onDismissTaskCard={threadReadOnly ? undefined : (turnId) => {
                    const current = session.dismissedTaskTurns ?? [];
                    if (current.includes(turnId)) return;
                    patchSession({
                      // Bounded: the settings blob is capped at 8KB server-side.
                      dismissedTaskTurns: [...current, turnId].slice(-100),
                    });
                  }}
                  onCreateTask={threadReadOnly ? undefined : createTaskFromTurn}
                  onOpenTicket={(ticketId) => navigate(`/tasks/${encodeURIComponent(ticketId)}`)}
                />
              ) : null}

              {!inTraceView ? (
                <>
                  <ChatColumnBottomNotices
                    threadId={threadId}
                    showScroll={showScroll}
                    scrollRef={scrollRef}
                    onHideScrollHint={() => setShowScroll(false)}
                    simulated={simulated}
                    modelUnavailable={modelUnavailable}
                    missingProvider={modelSource === "none"}
                  />

                  {threadId ? (
                    <OrchestrationControls
                      settings={session}
                      mode={mode}
                      threadId={threadId}
                      readOnly={threadReadOnly || !canWrite}
                      onChange={patchSession}
                    />
                  ) : null}

                  {threadId ? (
                    <PlanCard
                      threadId={threadId}
                      readOnly={threadReadOnly || !canWrite}
                    />
                  ) : null}

                  <Composer
                disabled={!canWrite || threadReadOnly || modelUnavailable || messagesQuery.isError}
                status={snapshot.status}
                restoredInput={restored}
                onConsumedRestore={() => setRestored(null)}
                onSend={(content, attachmentIds) =>
                  void handleSend(content, undefined, attachmentIds)}
                threadId={threadId}
                maxUploadMb={maxUploadMb}
                modelLabel={modelLabel}
                models={activeModels}
                modelValue={selectedModel}
                onModelChange={(model) => patchSession({ model })}
                kbs={kbsQuery.data?.items ?? []}
                kbIds={kbIds}
                onToggleKb={(kbId) => toggleIn("kbIds", kbId)}
                connectors={connectors}
                connectorIds={connectorIds}
                onToggleConnector={toggleConnector}
                onClearConnectors={() => patchSession({ connectorIds: [] })}
                experts={publishedAgents}
                subagents={expertSubagents}
                subagentIds={subagentIds}
                onToggleSubagent={(id) => toggleIn("subagentIds", id)}
                approvalPolicy={approvalPolicy}
                onApprovalPolicyChange={(policy) =>
                  patchSession({ approvalPolicy: policy })
                }
                mode={mode}
                onModeChange={(next) => patchSession({ mode: next })}
                workspaceScope={workspaceScope}
                onAttachmentUploaded={() => void workspaceQuery.refetch()}
                mentionFiles={workspaceQuery.data?.items ?? []}
                onNewThread={newThreadFromComposer}
                onExport={exportTranscript}
                onCompact={compactFromComposer}
                onNotice={notify}
                slashCommands={slashCommandsQuery.data?.items ?? []}
                slashCommandsLoading={slashCommandsQuery.isLoading}
                onTextAssist={assistText}
                streaming={composerBusy}
                onStop={handleStop}
                usage={chatUsage}
                queued={composerQueued}
                onQueue={(content, attachmentIds) =>
                  void handleQueue(content, attachmentIds)}
                onRemoveQueued={handleRemoveQueued}
              />
              </>
            ) : null}
            </div>
          </div>

          {threadId && activityVisible ? (
            <RunPanel
              threadId={threadId}
              trace={traceQuery.data?.items}
              readOnly={threadReadOnly || !canWrite}
              onClose={() => setActivityOpen(false)}
              agentName={activeAgent?.name}
              threadTitle={activeThread?.title}
            />
          ) : null}

          {dockOpen ? (
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label={ct("调整 Dock 宽度")}
              aria-valuemin={DOCK_MIN}
              aria-valuemax={dockMaxWidth}
              aria-valuenow={Math.round(dockWidth)}
              tabIndex={0}
              className={`${styles.dockResizer} ${dockResizing ? styles.dockResizing : ""}`}
              onPointerDown={beginDockResize}
              onDoubleClick={() => setDockWidth(DOCK_DEFAULT)}
              onKeyDown={(event) => {
                if (event.key === "ArrowLeft") {
                  event.preventDefault();
                  setDockWidth((current) => Math.min(
                    dockMaxWidth, current + 20,
                  ));
                } else if (event.key === "ArrowRight") {
                  event.preventDefault();
                  setDockWidth((current) => Math.max(DOCK_MIN, current - 20));
                }
              }}
            />
          ) : null}
          {dockOpen ? (
            <Dock
              width={dockWidth}
              threadId={threadId}
              scope={workspaceScope}
              scopeLabel={workspaceLabel}
              requestedPreview={requestedPreview}
              onConsumedPreview={() => setRequestedPreview(null)}
              tab={dockTab}
              onTab={setDockTab}
              onClose={() => setDockOpen(false)}
              trace={traceQuery.data?.items}
              traceLoading={traceQuery.isLoading}
              onOpenTrace={() => setTraceOpen(true)}
              tree={workspaceQuery.data}
              treeLoading={workspaceQuery.isLoading}
              onRefreshTree={() => void workspaceQuery.refetch()}
              onExpandWorkspace={() => {
                setDockOpen(false);
                setWorkspaceWidth((current) => Math.min(
                  current, workspaceMaxWidth,
                ));
                setWorkspaceOpen(true);
              }}
            />
          ) : null}
        </div>
      </section>

      <SessionsDrawer
        open={sessionsOpen}
        onOpenChange={setSessionsOpen}
        threadId={threadId}
        threads={threadsQuery.data?.items}
        threadsLoading={threadsQuery.isLoading}
        threadsError={threadsQuery.isError}
        agents={agentsQuery.data?.items ?? []}
        teams={teamsQuery.data?.items ?? []}
        teamsLoading={teamsQuery.isLoading}
        draftAgent={draftAgent}
        onSelectAgent={selectDraftAgent}
        onSelectThread={(id) => setParams({ threadId: id })}
        onCreate={handleCreate}
        onOpenTeam={() => navigate("/agents?tab=team")}
        onManage={() => {
          setSessionsOpen(false);
          setManageOpen(true);
        }}
        onRetry={() => void threadsQuery.refetch()}
        onRename={openRename}
        onPin={togglePin}
        onBranch={handleBranch}
        onDelete={setDeleteTarget}
        onUpgrade={handleUpgrade}
      />

      <ShareThreadDrawer
        target={shareTarget}
        onClose={() => setShareTarget(null)}
      />

      <TraceExplorer
        open={traceOpen}
        onOpenChange={setTraceOpen}
        threadTitle={activeThread?.title}
        trace={traceQuery.data?.items}
        loading={traceQuery.isLoading}
      />

      <ContextBudgetDialog
        threadId={threadId}
        turnId={latestTurnId}
        open={contextOpen}
        onOpenChange={setContextOpen}
        canWrite={canWrite && !threadReadOnly}
        onNotice={(message) => toast.success(message)}
        onError={(message) => toast.error(message)}
      />

      <CitationSourceDrawer
        citation={openCitation}
        onClose={() => setOpenCitation(null)}
      />

      <RenameThreadDialog
        open={renameTarget !== null}
        value={renameValue}
        onValueChange={setRenameValue}
        onClose={() => setRenameTarget(null)}
        onSave={saveRename}
        pending={updateThread.isPending}
      />

      <DeleteThreadDialog
        open={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        onConfirm={confirmDelete}
        pending={deleteThread.isPending}
      />

      <ThreadManageDialog
        open={manageOpen}
        onOpenChange={setManageOpen}
        threads={threadsQuery.data?.items}
        agents={agentsQuery.data?.items ?? []}
        pending={bulkThreadAction.isPending}
        onAction={handleBulkThreadAction}
      />

      {workspaceOpen ? (
        <>
          <div
            role="separator"
            aria-label={ct("调整工作区宽度")}
            aria-orientation="vertical"
            aria-valuemin={WORKSPACE_MIN}
            aria-valuemax={workspaceMaxWidth}
            aria-valuenow={Math.round(workspaceWidth)}
            tabIndex={0}
            className={`${styles.workspaceResizer} ${
              workspaceResizing ? styles.workspaceResizing : ""
            }`}
            data-testid="workspace-resizer"
            onPointerDown={beginWorkspaceResize}
            onDoubleClick={() => setWorkspaceWidth(WORKSPACE_DEFAULT)}
            onKeyDown={(event) => {
              if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
              event.preventDefault();
              const delta = event.key === "ArrowLeft" ? 16 : -16;
              setWorkspaceWidth((current) => Math.max(
                WORKSPACE_MIN,
                Math.min(workspaceMaxWidth, current + delta),
              ));
            }}
          />
          <WorkspacePage
            scope={workspaceScope}
            label={workspaceLabel}
            width={workspaceWidth}
            onClose={() => setWorkspaceOpen(false)}
          />
        </>
      ) : null}
    </div>
  );
}
