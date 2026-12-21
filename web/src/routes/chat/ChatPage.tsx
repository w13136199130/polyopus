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
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { Button, Dialog, Drawer, ErrorState, PageLoading, StreamConnectingIndicator, useToast } from "@/components/ui";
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
  useBranchMessage,
  useBranchThread,
  useCreateThread,
  useDeleteThread,
  useEditTurn,
  useMessages,
  useModels,
  useRegenerateTurn,
  useStopTurn,
  useThreadTrace,
  useThreads,
  useUpdateThread,
  useWorkspaceTree,
} from "@/features/chat/api";
import {
  pendingApprovalsForTurn,
  useAnswerAttention,
  useAttentions,
} from "@/lib/api/hooks";
import type { Message, SteerItem, Thread, ThreadSettings } from "@/lib/api/wire";
import { threads as threadsApi } from "@/lib/api/endpoints";
import { useChatStream } from "@/features/chat/useChatStream";
import { quotaMessage } from "@/features/usage/quotaMessage";
import { ChatHeader } from "@/features/chat/components/ChatHeader";
import { ContextBudgetDialog } from "@/features/chat/components/ContextBudgetDialog";
import { Composer } from "@/features/chat/components/Composer";
import { Dock, type DockTab } from "@/features/chat/components/Dock";
import { TraceExplorer } from "@/features/chat/components/TraceExplorer";
import { MessageList } from "@/features/chat/components/MessageList";
import { ThreadRail } from "@/features/chat/components/ThreadRail";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import { WorkspacePage } from "@/routes/workspace/WorkspacePage";
import styles from "./ChatPage.module.css";

const DOCK_KEY = "poly:chat-dock";
const DOCK_TAB_KEY = "poly:chat-dock-tab";
const DOCK_WIDTH_KEY = "poly:chat-dock-width";
const RAIL_OPEN_KEY = "poly:chat-rail-open";
const RAIL_WIDTH_KEY = "poly:chat-rail-width";
const WORKSPACE_WIDTH_KEY = "poly:chat-workspace-width";
const DOCK_MIN = 320;
const DOCK_MAX = 960;
const RAIL_MIN = 240;
const RAIL_MAX = 420;
const WORKSPACE_MIN = 420;
const WORKSPACE_MAX = 960;
/** Fallback before the chat root has been measured. */
const APP_SIDEBAR = 232;
const CHAT_MIN = 320;
const LAYOUT_GAP = 32;

function availableWidth(rootWidth: number): number {
  return rootWidth > 0
    ? rootWidth
    : Math.max(0, window.innerWidth - APP_SIDEBAR);
}

function maxDockWidth(
  rootWidth: number, railWidth: number, railOpen: boolean,
): number {
  const rail = railOpen ? railWidth : 0;
  return Math.max(
    DOCK_MIN,
    Math.min(
      DOCK_MAX,
      availableWidth(rootWidth) - rail - CHAT_MIN - LAYOUT_GAP,
    ),
  );
}

function maxRailWidth(
  rootWidth: number, dockOpen: boolean, dockWidth: number,
  workspaceOpen = false, workspaceWidth = 0,
): number {
  return Math.max(
    RAIL_MIN,
    Math.min(
      RAIL_MAX,
      availableWidth(rootWidth)
        - (dockOpen ? dockWidth : 0)
        - (workspaceOpen ? workspaceWidth : 0)
        - CHAT_MIN - LAYOUT_GAP,
    ),
  );
}

function maxWorkspaceWidth(
  rootWidth: number, railWidth: number, railOpen: boolean,
): number {
  return Math.max(
    WORKSPACE_MIN,
    Math.min(
      WORKSPACE_MAX,
      availableWidth(rootWidth) - (railOpen ? railWidth : 0)
        - CHAT_MIN - LAYOUT_GAP,
    ),
  );
}

function readDockWidth(): number {
  try {
    const raw = Number(localStorage.getItem(DOCK_WIDTH_KEY));
    if (Number.isFinite(raw) && raw >= DOCK_MIN && raw <= DOCK_MAX) return raw;
  } catch {
    /* private mode */
  }
  return 400;
}

function readRailWidth(): number {
  try {
    const raw = Number(localStorage.getItem(RAIL_WIDTH_KEY));
    if (Number.isFinite(raw) && raw >= RAIL_MIN && raw <= RAIL_MAX) return raw;
  } catch {
    /* private mode */
  }
  return 280;
}

function readWorkspaceWidth(): number {
  try {
    const raw = Number(localStorage.getItem(WORKSPACE_WIDTH_KEY));
    if (Number.isFinite(raw) && raw >= WORKSPACE_MIN && raw <= WORKSPACE_MAX) {
      return raw;
    }
  } catch {
    /* private mode */
  }
  return 680;
}

function readBool(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : raw === "1";
  } catch {
    return fallback;
  }
}

function readTab(): DockTab {
  try {
    const raw = localStorage.getItem(DOCK_TAB_KEY);
    if (
      raw === "files" || raw === "workspace" || raw === "browser"
      || raw === "trace" || raw === "terminal"
    ) {
      return raw;
    }
  } catch {
    /* private mode */
  }
  return "files";
}

export function ChatPage() {
  const { user } = useSession();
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
  const branchThread = useBranchThread();
  const branchMessage = useBranchMessage();
  const stopTurn = useStopTurn();
  const regenerateTurn = useRegenerateTurn();
  const editTurn = useEditTurn();
  const messagesQuery = useMessages(threadId);
  const attentionsQuery = useAttentions();
  const answerMutation = useAnswerAttention();
  const modelsQuery = useModels();
  const kbsQuery = useKnowledgeBases();
  const connectorsQuery = useConnectorInstances();

  const [restored, setRestored] = useState<string | null>(null);
  const [pendingSend, setPendingSend] = useState<{
    content: string; attachmentIds?: string[];
  } | null>(null);
  const [pendingMode, setPendingMode] = useState<"act" | "ask" | "plan">("act");
  const toast = useToast();
  function notify(message: string) {
    if (/失败|不支持|未配置|不能|无法|请先/.test(message)) toast.warning(message);
    else toast.success(message);
  }
  const [showScroll, setShowScroll] = useState(false);
  const queryClient = useQueryClient();
  const [queued, setQueued] = useState<Array<{ text: string; attachmentIds?: string[] }>>([]);
  const [steers, setSteers] = useState<Array<{
    key: string; clientPendingId?: string; steerId?: string; text: string; status: string;
  }>>([]);
  const [dockOpen, setDockOpen] = useState(() => readBool(DOCK_KEY, false));
  const [dockWidth, setDockWidth] = useState(readDockWidth);
  const [dockResizing, setDockResizing] = useState(false);
  const [railOpen, setRailOpen] = useState(() => readBool(RAIL_OPEN_KEY, true));
  const [railWidth, setRailWidth] = useState(readRailWidth);
  const [railResizing, setRailResizing] = useState(false);
  const [workspaceWidth, setWorkspaceWidth] = useState(readWorkspaceWidth);
  const [workspaceResizing, setWorkspaceResizing] = useState(false);
  const [rootWidth, setRootWidth] = useState(0);
  const [traceOpen, setTraceOpen] = useState(false);
  const [contextOpen, setContextOpen] = useState(false);
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [dockTab, setDockTab] = useState<DockTab>(readTab);
  const [workspaceOpen, setWorkspaceOpen] = useState(false);
  const [requestedPreview, setRequestedPreview] = useState<{
    path: string; key: number;
  } | null>(null);
  const [renameTarget, setRenameTarget] = useState<Thread | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<Thread | null>(null);
  const [shareTarget, setShareTarget] = useState<Thread | null>(null);

  const onRollback = useCallback((content: string) => setRestored(content), []);
  const onSendError = useCallback((error: unknown) => {
    const text = quotaMessage(error)
      ?? (error instanceof Error ? error.message : null)
      ?? "发送失败，请稍后重试";
    toast.error(text);
  }, [toast]);
  const { store, send, trackTurn, transport } = useChatStream(threadId, onRollback, onSendError);
  const snapshot = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  // Just-created thread that has not sent anything yet; covers the window
  // before the threads list refetches (rapid 新建 clicks must not pile up).
  const draftThreadRef = useRef<{ threadId: string; agentId: string | null } | null>(null);
  useEffect(() => {
    const element = rootRef.current;
    if (!element) return;
    const update = () => setRootWidth(element.clientWidth);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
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
      { title: "新对话", agentId: null },
      { onSuccess: (thread) => setParams({ threadId: thread.threadId }) },
    );
  }, [newRequested, canWrite, params, setParams, createThread]);
  const activeModels = modelsQuery.data?.items ?? [];
  const modelSource = modelsQuery.data?.source;
  const simulated = modelSource === "fake";
  const modelLabel = modelSource === "fake"
    ? "FakeModel（模拟输出）"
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

  useEffect(() => {
    try {
      localStorage.setItem(DOCK_KEY, dockOpen ? "1" : "0");
    } catch {
      /* ignore */
    }
  }, [dockOpen]);

  useEffect(() => {
    try {
      localStorage.setItem(DOCK_TAB_KEY, dockTab);
    } catch {
      /* ignore */
    }
  }, [dockTab]);

  useEffect(() => {
    try {
      localStorage.setItem(DOCK_WIDTH_KEY, String(dockWidth));
    } catch {
      /* ignore */
    }
  }, [dockWidth]);

  useEffect(() => {
    const toggle = () => setRailOpen((open) => !open);
    window.addEventListener("poly:toggle-chat-rail", toggle);
    return () => window.removeEventListener("poly:toggle-chat-rail", toggle);
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(RAIL_OPEN_KEY, railOpen ? "1" : "0");
    } catch {
      /* ignore */
    }
  }, [railOpen]);

  useEffect(() => {
    try {
      localStorage.setItem(RAIL_WIDTH_KEY, String(railWidth));
    } catch {
      /* ignore */
    }
  }, [railWidth]);

  useEffect(() => {
    try {
      localStorage.setItem(WORKSPACE_WIDTH_KEY, String(workspaceWidth));
    } catch {
      /* ignore */
    }
  }, [workspaceWidth]);

  useEffect(() => {
    if (rootWidth <= 0) return;
    function clamp() {
      setDockWidth((current) => Math.min(
        current, maxDockWidth(rootWidth, railWidth, railOpen),
      ));
      setRailWidth((current) => Math.min(
        current,
        maxRailWidth(
          rootWidth, dockOpen, dockWidth, workspaceOpen, workspaceWidth,
        ),
      ));
      setWorkspaceWidth((current) => Math.min(
        current, maxWorkspaceWidth(rootWidth, railWidth, railOpen),
      ));
    }
    clamp();
    window.addEventListener("resize", clamp);
    return () => window.removeEventListener("resize", clamp);
  }, [
    rootWidth, railWidth, railOpen, dockOpen, dockWidth, workspaceOpen,
    workspaceWidth,
  ]);

  function beginDockResize(event: ReactPointerEvent<HTMLDivElement>) {
    event.preventDefault();
    setDockResizing(true);
    const max = maxDockWidth(rootWidth, railWidth, railOpen);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    function move(moveEvent: PointerEvent) {
      const next = Math.min(
        Math.max(DOCK_MIN, window.innerWidth - moveEvent.clientX),
        Math.max(DOCK_MIN, max),
      );
      setDockWidth(next);
    }
    function stop() {
      setDockResizing(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  }

  function beginRailResize(event: ReactPointerEvent<HTMLDivElement>) {
    event.preventDefault();
    setRailResizing(true);
    const startX = event.clientX;
    const startWidth = railWidth;
    const max = maxRailWidth(
      rootWidth, dockOpen, dockWidth, workspaceOpen, workspaceWidth,
    );
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    function move(moveEvent: PointerEvent) {
      const next = Math.max(
        RAIL_MIN,
        Math.min(max, startWidth + moveEvent.clientX - startX),
      );
      setRailWidth(next);
    }
    function stop() {
      setRailResizing(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  }

  function beginWorkspaceResize(event: ReactPointerEvent<HTMLDivElement>) {
    event.preventDefault();
    setWorkspaceResizing(true);
    const startX = event.clientX;
    const startWidth = workspaceWidth;
    const max = maxWorkspaceWidth(rootWidth, railWidth, railOpen);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    function move(moveEvent: PointerEvent) {
      const next = Math.max(
        WORKSPACE_MIN,
        Math.min(max, startWidth + startX - moveEvent.clientX),
      );
      setWorkspaceWidth(next);
    }
    function stop() {
      setWorkspaceResizing(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  }
  // flush the fallback queue one message at a time once the active turn ends
  useEffect(() => {
    if (!threadId || queued.length === 0 || modelUnavailable) return;
    if (threadReadOnly) return;
    if (snapshot.status !== "finished" && snapshot.status !== "idle") return;
    const [next, ...rest] = queued;
    setQueued(rest);
    void send(next.text, mode, next.attachmentIds).then((ok) => {
      if (!ok) setRestored(next.text);
    });
  }, [threadId, queued, snapshot.status, send, modelUnavailable, mode, threadReadOnly]);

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
    ?? (workspaceAgentId ? "专家工作区" : "我的文件");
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
  const connectorIds = session.connectorIds ?? [];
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
    toast.success(`已创建任务 ${ticket.ticketId}`);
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
      || Boolean(active?.preview);
    const draft = draftThreadRef.current;
    const alreadyDraft = Boolean(threadId)
      && !sentSomething
      && (active
        ? (active.agentId ?? null) === target
        : draft?.threadId === threadId && draft.agentId === target);
    if (alreadyDraft) {
      toast.info("当前对话还没有发送消息，已沿用这个会话。");
      return;
    }
    createThread.mutate(
      { title: "新对话", agentId: target },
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
      toast.warning("共享会话为只读，不能发送消息。");
      return;
    }
    if (modelUnavailable) {
      toast.warning("尚未配置可用模型，请先在管理端配置 provider 或环境变量。");
      return;
    }
    if (threadId && composerBusy) {
      // prototype: sending while a turn runs queues the text instead of
      // racing a second turn; the next send flushes after turn.finished.
      setQueued((current) => [
        ...current.slice(-4), { text: content, attachmentIds },
      ]);
      return;
    }
    if (!threadId) {
      setPendingSend({ content, attachmentIds });
      setPendingMode(overrideMode ?? mode);
      createThread.mutate(
        { title: content.slice(0, 24) || "新对话", agentId: draftAgent || null },
        {
          onSuccess: (thread) => setParams({ threadId: thread.threadId }),
          onError: () => {
            setPendingSend(null);
            setRestored(content);
            toast.error("会话创建失败，草稿已保留。");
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
      toast.warning("先新建会话，再选择模型、知识库或连接器。");
      return;
    }
    if (threadReadOnly) {
      toast.warning("共享会话为只读，不能修改会话设置。");
      return;
    }
    updateThread.mutate({ threadId, settings: { ...session, ...patch } });
  }

  function toggleIn(key: "kbIds" | "connectorIds" | "subagentIds", id: string) {
    const list = (session[key] ?? []) as string[];
    const next = list.includes(id) ? list.filter((item) => item !== id) : [...list, id];
    patchSession({ [key]: next });
  }

  function handleShare(thread: Thread) {
    setShareTarget(thread);
  }

  function copyShareLink(thread: Thread) {
    const url = `${window.location.origin}/chat?threadId=${encodeURIComponent(thread.threadId)}`;
    if (!navigator.clipboard) {
      toast.info(url);
      return;
    }
    void navigator.clipboard
      .writeText(url)
      .then(() => toast.success("会话链接已复制（需登录且已授权后访问）。"))
      .catch(() => toast.error(url));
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
          toast.success("会话已重命名。");
        },
        onError: () => toast.error("重命名失败，请重试。"),
      },
    );
  }

  function togglePin(thread: Thread) {
    updateThread.mutate(
      { threadId: thread.threadId, pinned: !thread.pinned },
      {
        onSuccess: () =>
          toast.success(thread.pinned ? "已取消置顶。" : "已置顶该会话。"),
        onError: () => toast.error("操作失败，请重试。"),
      },
    );
  }

  function handleBranch(thread: Thread) {
    branchThread.mutate(thread.threadId, {
      onSuccess: (clone) => {
        setParams({ threadId: clone.threadId });
        toast.success("已从当前会话创建分支。");
      },
      onError: () => toast.error("创建分支失败，请重试。"),
    });
  }

  function confirmDelete(compact: boolean) {
    if (!deleteTarget) return;
    const target = deleteTarget;
    deleteThread.mutate({ threadId: target.threadId, compact }, {
      onSuccess: () => {
        setDeleteTarget(null);
        if (threadId === target.threadId) setParams({});
        toast.success(compact ? "会话已删除并整理。" : "会话已删除。");
      },
      onError: () => toast.error("删除失败，请重试。"),
    });
  }

  function exportTranscript() {
    const items = messagesQuery.data?.items ?? [];
    if (!items.length) {
      toast.info("当前会话还没有消息可导出。");
      return;
    }
    const title = activeThread?.title || "对话";
    const body = items
      .map((message) => `## ${message.role === "user" ? "我" : "助手"}\n\n${message.content}`)
      .join("\n\n");
    const blob = new Blob([`# ${title}\n\n${body}\n`], {
      type: "text/markdown;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${title.replace(/[/\\?%*:|"<>]/g, "-")}.md`;
    anchor.click();
    URL.revokeObjectURL(url);
  }

  function newThreadFromComposer() {
    handleCreate(activeThread?.agentId ?? null);
  }

  function handleStop() {
    if (!threadId || !snapshot.turnId) return;
    stopTurn.mutate({ threadId, turnId: snapshot.turnId });
  }

  /**
   * A server-started turn (regenerate/edit) may finish before the SSE client
   * is tracking it. Track it for live painting, then fall back to the
   * projection if no delta ever arrives.
   */
  function trackServerTurn(turnId: string) {
    trackTurn(turnId);
    window.setTimeout(() => {
      void messagesQuery.refetch().then(() => {
        const snap = store.getSnapshot();
        if (snap.turnId === turnId && snap.status === "streaming" && !snap.text) {
          store.resetToIdle();
        }
      });
    }, 1_500);
  }

  function handleRegenerate(turnId: string) {
    if (!threadId) return;
    regenerateTurn.mutate(
      { threadId, turnId },
      {
        onSuccess: (result) => trackServerTurn(result.turnId),
        onError: (error) => toast.error(`重新生成失败：${error instanceof Error ? error.message : "请稍后重试"}`),
      },
    );
  }

  function handleEditMessage(message: Message, content: string) {
    if (!threadId || !message.turnId) return;
    editTurn.mutate(
      { threadId, turnId: message.turnId, content },
      {
        onSuccess: (result) => trackServerTurn(result.turnId),
        onError: (error) => toast.error(`编辑失败：${error instanceof Error ? error.message : "请稍后重试"}`),
      },
    );
  }

  function handleBranchMessage(message: Message) {
    if (!threadId) return;
    branchMessage.mutate(
      { threadId, messageId: message.messageId },
      {
        onSuccess: (clone) => {
          setParams({ threadId: clone.threadId });
          toast.success("已从该回答创建分支。");
        },
        onError: (error) => toast.error(
          "创建分支失败：" + (error instanceof Error ? error.message : "请稍后重试"),
        ),
      },
    );
  }

  function handleFollowUp(action: "trace" | "share") {
    if (action === "trace") {
      setTraceOpen(true);
      return;
    }
    const last = [...(messagesQuery.data?.items ?? [])]
      .reverse()
      .find((message) => message.role === "assistant");
    if (!last) return;
    if (!navigator.clipboard) {
      toast.warning("当前环境不支持剪贴板。");
      return;
    }
    void navigator.clipboard
      .writeText(last.content)
      .then(() => toast.success("结论已复制到剪贴板。"))
      .catch(() => toast.error("复制失败，请手动选择文本。"));
  }

  const approvals = pendingApprovalsForTurn(
    attentionsQuery.data?.items, snapshot.turnId,
  );
  const composerBusy =
    snapshot.status === "optimistic" || snapshot.status === "streaming";
  const latestTurnId = [...(messagesQuery.data?.items ?? [])]
    .reverse()
    .find((message) => message.turnId)?.turnId ?? null;
  const publishedAgents = (agentsQuery.data?.items ?? []).filter(
    (agent) =>
      agent.status === "published"
      && agent.agentId !== activeThread?.agentId,
  );
  const subagentOwnerId = activeThread?.agentId ?? (draftAgent || null);
  const subagentsQuery = useSubagents(subagentOwnerId);
  const expertSubagents = subagentsQuery.data?.items ?? [];
  const activeSteerTurnId = snapshot.turnId ?? latestTurnId;

  // CHAT-016: opening a conversation clears its unread badge (idempotent).
  useEffect(() => {
    if (!threadId || !activeThread) return;
    if ((activeThread.unreadCount ?? 0) <= 0) return;
    void threadsApi.markRead(threadId).then(() => {
      void queryClient.invalidateQueries({ queryKey: ["threads"] });
    }).catch(() => undefined);
  }, [threadId, activeThread, queryClient]);

  useEffect(() => {
    setSteers([]);
  }, [threadId]);

  // Persisted steer queue survives refresh: reload queued items for the turn.
  useEffect(() => {
    if (!activeSteerTurnId) return;
    let cancelled = false;
    void threadsApi.steers(activeSteerTurnId, "queued").then((res) => {
      if (cancelled) return;
      setSteers(res.items
        .filter((item: SteerItem) => item.status === "queued")
        .map((item: SteerItem) => ({
          key: item.clientPendingId ?? item.id,
          clientPendingId: item.clientPendingId ?? undefined,
          steerId: item.id,
          text: item.text
            ?? (typeof item.content === "string" ? item.content : "插话"),
          status: item.status,
        })));
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [activeSteerTurnId]);

  useEffect(() => {
    if (snapshot.status === "finished" || snapshot.status === "idle") {
      setSteers([]);
    }
  }, [snapshot.status]);

  // ack / drained / removed / rejected settle the optimistic queue rows.
  useEffect(() => {
    const off = transport.onFrame((frame) => {
      if (!frame.type.startsWith("steer.")) return;
      const payload = (frame.payload ?? {}) as Record<string, unknown>;
      const sid = String(payload.steer_id ?? payload.steerId ?? "");
      const cpid = String(payload.clientPendingId ?? "");
      if (frame.type === "steer.queued") {
        setSteers((current) => current.map((item) =>
          (cpid && item.clientPendingId === cpid) || (sid && item.steerId === sid)
            ? { ...item, steerId: sid || item.steerId, status: "queued" }
            : item));
        return;
      }
      setSteers((current) => current.filter((item) =>
        !((sid && item.steerId === sid) || (cpid && item.clientPendingId === cpid))));
      if (frame.type === "steer.drained" && threadId) {
        void queryClient.invalidateQueries({ queryKey: ["messages", threadId] });
      }
    });
    return off;
  }, [transport, threadId, queryClient]);

  async function handleQueue(content: string, attachmentIds?: string[]) {
    if (
      attachmentIds?.length
      || !activeSteerTurnId
      || snapshot.status !== "streaming"
    ) {
      setQueued((current) => [
        ...current.slice(-4), { text: content, attachmentIds },
      ]);
      return;
    }
    const clientPendingId = `steer-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
    setSteers((current) => [...current, {
      key: clientPendingId,
      clientPendingId,
      text: content,
      status: "pending",
    }]);
    try {
      const ack = await threadsApi.steerTurn(
        activeSteerTurnId, content, clientPendingId,
      );
      setSteers((current) => current.map((item) =>
        item.clientPendingId === clientPendingId
          ? { ...item, steerId: ack.id, status: "queued" }
          : item));
    } catch (error) {
      setSteers((current) =>
        current.filter((item) => item.clientPendingId !== clientPendingId));
      setRestored(content);
      toast.error(
        error instanceof Error ? `插话失败：${error.message}` : "插话失败，已恢复输入。",
      );
    }
  }

  function handleRemoveQueued(index: number) {
    if (index < steers.length) {
      const target = steers[index];
      setSteers((current) => current.filter((_, i) => i !== index));
      if (target.steerId && activeSteerTurnId) {
        void threadsApi.removeSteer(activeSteerTurnId, target.steerId).catch((error) => {
          setSteers((current) => [target, ...current]);
          toast.error(
            error instanceof Error ? `撤回失败：${error.message}` : "撤回失败",
          );
        });
      }
      return;
    }
    const localIndex = index - steers.length;
    setQueued((current) => current.filter((_, i) => i !== localIndex));
  }

  const composerQueued = [
    ...steers.map((item) => ({
      key: item.key, text: item.text, status: item.status,
    })),
    ...queued.map((item, index) => ({
      key: `local-${index}-${item.text}`, text: item.text,
    })),
  ];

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
          onRetry={() => void threadsQuery.refetch()}
          onRename={openRename}
          onPin={togglePin}
          onBranch={handleBranch}
          onDelete={setDeleteTarget}
        />
      ) : null}

      {railOpen ? (
        <div
          role="separator"
          aria-label="调整会话列表宽度"
          aria-orientation="vertical"
          tabIndex={0}
          className={`${styles.railResizer} ${railResizing ? styles.railResizing : ""}`}
          onPointerDown={beginRailResize}
          onDoubleClick={() => setRailWidth(280)}
          onKeyDown={(event) => {
            if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
            event.preventDefault();
            const delta = event.key === "ArrowLeft" ? -16 : 16;
            setRailWidth((current) => Math.max(
              RAIL_MIN,
              Math.min(
                maxRailWidth(
                  rootWidth, dockOpen, dockWidth, workspaceOpen, workspaceWidth,
                ),
                current + delta,
              ),
            ));
          }}
        />
      ) : null}

      <section className={styles.main}>
        <ChatHeader
          thread={activeThread}
          agent={activeAgent}
          modelLabel={selectedModel || modelLabel}
          mode={mode === "ask" ? "Ask" : mode === "plan" ? "Plan" : "Act"}
          dockOpen={dockOpen}
          onToggleDock={() => {
            if (!dockOpen) setWorkspaceOpen(false);
            setDockOpen(!dockOpen);
          }}
          railOpen={railOpen}
          onToggleRail={() => setRailOpen((open) => !open)}
          compact={workspaceOpen}
          onShare={handleShare}
          onRename={openRename}
          onPin={togglePin}
          onBranch={handleBranch}
          onDelete={setDeleteTarget}
          onOpenSessions={() => setSessionsOpen(true)}
          onOpenContext={() => setContextOpen(true)}
        />

        <div className={styles.bodyRow}>
          <div className={styles.chatCol}>
            {snapshot.connection === "reconnecting" ? (
              <div className={styles.connecting}><StreamConnectingIndicator /></div>
            ) : null}
            {threadReadOnly ? (
              <div
                role="banner"
                className={styles.readonly}
                data-testid="thread-readonly-banner"
              >
                共享会话（只读）：可以查看消息，仅创建者可继续发送、修改或删除。
              </div>
            ) : !canWrite ? (
              <div role="banner" className={styles.readonly}>
                只读角色：可以查看会话与数据，不能发送消息或修改配置。
              </div>
            ) : null}

            {threadId && messagesQuery.isLoading ? (
              <PageLoading label="载入消息…" />
            ) : threadId && messagesQuery.isError ? (
              <div className={styles.chatError}>
                <ErrorState
                  message="消息加载失败；重试不会丢失当前草稿"
                  onRetry={() => void messagesQuery.refetch()}
                />
                <Button size="sm" variant="secondary" onClick={() => handleCreate(null)}>
                  新建对话
                </Button>
              </div>
            ) : (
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
                  setDockTab("workspace");
                  setRequestedPreview({ path, key: Date.now() });
                }}
                agentName={activeAgent?.name}
                onFollowUp={handleFollowUp}
                onNotice={notify}
                readOnly={threadReadOnly}
                onRegenerate={threadReadOnly ? undefined : handleRegenerate}
                onBranch={threadReadOnly ? undefined : handleBranchMessage}
                onEditMessage={threadReadOnly ? undefined : handleEditMessage}
                turnActive={composerBusy || snapshot.status === "waiting_approval"}
                latestTurnId={latestTurnId}
                approvals={approvals}
                approvalBusy={answerMutation.isPending}
                onModeAction={threadReadOnly ? undefined : (action, payload) => {
                  if (action === "execute_plan") {
                    patchSession({ mode: "act" });
                    void handleSend("请执行上面的计划。", "act");
                  } else if (action === "skip_ask") {
                    patchSession({ mode: "act" });
                    void handleSend("跳过澄清，按你的理解直接执行。", "act");
                  } else if (action === "answer_ask") {
                    if (payload?.trim()) void handleSend(payload, "ask");
                  } else if (action === "create_ticket") {
                    const plan = payload?.trim() ?? "";
                    const title = plan.split("\n").map((line) => line.trim())
                      .find(Boolean)?.replace(/^#+\s*/, "").slice(0, 80)
                      || "执行计划";
                    createTicket.mutate({ title, content: plan }, {
                      onSuccess: (ticket) => {
                        toast.success(`已创建任务 ${ticket.ticketId}`);
                        navigate(`/tasks?ticketId=${encodeURIComponent(ticket.ticketId)}`);
                      },
                      onError: () => toast.error("创建任务失败，请重试。"),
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
            )}

            {threadId && showScroll ? (
              <button
                type="button"
                aria-label="回到底部"
                data-testid="scroll-bottom"
                className={styles.scrollBtn}
                onClick={() => {
                  const node = scrollRef.current;
                  if (node) {
                    node.scrollTop = node.scrollHeight;
                    setShowScroll(false);
                  }
                }}
              >
                ↓
              </button>
            ) : null}

            {simulated ? (
              <div className={styles.modelAlert} role="status" data-testid="model-simulated">
                <span>
                  <b>模拟输出（FakeModel）</b>
                  <span>当前未接入真实模型，仅用于开发/测试；回复不会调用任何外部模型。</span>
                </span>
                <Link to="/admin?tab=models">配置模型</Link>
              </div>
            ) : null}

            {modelUnavailable ? (
              <div className={styles.modelAlert} role="alert" data-testid="model-missing">
                <span>
                  <b>尚未配置可用模型</b>
                  <span>
                    {modelSource === "none"
                      ? "请先在管理端配置 provider 或设置环境变量；当前无法调用模型。"
                      : "环境变量缺少 API Key；当前无法发送消息。"}
                  </span>
                </span>
                <Link to="/admin?tab=models">配置模型</Link>
              </div>
            ) : null}

            <Composer
              disabled={!canWrite || threadReadOnly || modelUnavailable || messagesQuery.isError}
              status={snapshot.status}
              restoredInput={restored}
              onConsumedRestore={() => setRestored(null)}
              onSend={(content, attachmentIds) =>
                void handleSend(content, undefined, attachmentIds)}
              threadId={threadId}
              modelLabel={modelLabel}
              models={activeModels}
              modelValue={selectedModel}
              onModelChange={(model) => patchSession({ model })}
              kbs={kbsQuery.data?.items ?? []}
              kbIds={kbIds}
              onToggleKb={(kbId) => toggleIn("kbIds", kbId)}
              connectors={connectorsQuery.data?.items ?? []}
              connectorIds={connectorIds}
              onToggleConnector={(id) => toggleIn("connectorIds", id)}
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
              mentionFiles={workspaceQuery.data?.items ?? []}
              onNewThread={newThreadFromComposer}
              onExport={exportTranscript}
              onNotice={notify}
              streaming={composerBusy}
              onStop={handleStop}
              usage={chatUsage}
              queued={composerQueued}
              onQueue={(content, attachmentIds) =>
                void handleQueue(content, attachmentIds)}
              onRemoveQueued={handleRemoveQueued}
            />
          </div>

          {dockOpen ? (
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label="调整 Dock 宽度"
              tabIndex={0}
              className={`${styles.dockResizer} ${dockResizing ? styles.dockResizing : ""}`}
              onPointerDown={beginDockResize}
              onDoubleClick={() => setDockWidth(400)}
              onKeyDown={(event) => {
                if (event.key === "ArrowLeft") {
                  event.preventDefault();
                  setDockWidth((current) => Math.min(
                    maxDockWidth(rootWidth, railWidth, railOpen), current + 20,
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
                  current, maxWorkspaceWidth(rootWidth, railWidth, railOpen),
                ));
                setWorkspaceOpen(true);
              }}
            />
          ) : null}
        </div>
      </section>

      <Drawer
        open={sessionsOpen}
        onOpenChange={setSessionsOpen}
        title="会话"
        description="选择或新建一个对话"
        width={340}
      >
        <ThreadRail
          embedded
          threads={threadsQuery.data?.items}
          loading={threadsQuery.isLoading}
          activeId={threadId}
          error={threadsQuery.isError}
          agents={agentsQuery.data?.items ?? []}
          teams={teamsQuery.data?.items ?? []}
          teamsLoading={teamsQuery.isLoading}
          selectedAgentId={draftAgent}
          onSelectAgent={selectDraftAgent}
          onSelect={(id) => {
            setParams({ threadId: id });
            setSessionsOpen(false);
          }}
          onCreate={(agentId) => {
            handleCreate(agentId);
            setSessionsOpen(false);
          }}
          onOpenTeam={() => {
            setSessionsOpen(false);
            navigate("/agents?tab=team");
          }}
          onRetry={() => void threadsQuery.refetch()}
          onRename={openRename}
          onPin={togglePin}
          onBranch={handleBranch}
          onDelete={setDeleteTarget}
        />
      </Drawer>

      <Drawer
        open={shareTarget !== null}
        onOpenChange={(open) => { if (!open) setShareTarget(null); }}
        title="共享会话"
        description="仅创建者可设置访问范围；共享后其他成员只读查看。"
        width={420}
      >
        {shareTarget ? (
          <>
            <GroupGrantPicker
              resourceType="thread"
              resourceKey={shareTarget.threadId}
              canEdit={!shareTarget.readOnly}
              onNotice={(message) => toast.success(message)}
              onError={(message) => toast.error(message)}
            />
            <div className={styles.dialogSpacer} />
            <Button
              size="sm"
              variant="outline"
              data-testid="thread-copy-link"
              onClick={() => copyShareLink(shareTarget)}
            >
              复制会话链接
            </Button>
          </>
        ) : null}
      </Drawer>

      <TraceExplorer
        open={traceOpen}
        onOpenChange={setTraceOpen}
        threadTitle={activeThread?.title}
        trace={traceQuery.data?.items}
        loading={traceQuery.isLoading}
      />

      <ContextBudgetDialog
        threadId={threadId}
        open={contextOpen}
        onOpenChange={setContextOpen}
        canWrite={canWrite && !threadReadOnly}
        onNotice={(message) => toast.success(message)}
        onError={(message) => toast.error(message)}
      />

      <Dialog
        open={renameTarget !== null}
        onOpenChange={(open) => {
          if (!open) setRenameTarget(null);
        }}
        title="重命名会话"
        footer={
          <>
            <Button variant="secondary" onClick={() => setRenameTarget(null)}>
              取消
            </Button>
            <Button
              loading={updateThread.isPending}
              onClick={saveRename}
              disabled={!renameValue.trim()}
            >
              保存
            </Button>
          </>
        }
      >
        <label className={styles.dialogLabel}>
          会话名称
          <input
            autoFocus
            value={renameValue}
            maxLength={200}
            onChange={(event) => setRenameValue(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") saveRename();
            }}
          />
        </label>
      </Dialog>

      <Dialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null);
        }}
        title="删除这段会话？"
        width={400}
        align="top"
        footer={
          <>
            <Button variant="secondary" onClick={() => setDeleteTarget(null)}>
              取消
            </Button>
            <span className={styles.dialogSpacer} />
            <Button
              variant="outline"
              loading={deleteThread.isPending}
              onClick={() => confirmDelete(false)}
            >
              只删除
            </Button>
            <Button
              variant="danger"
              data-testid="thread-delete-compact"
              loading={deleteThread.isPending}
              onClick={() => confirmDelete(true)}
            >
              删除并整理
            </Button>
          </>
        }
      >
        <p className={styles.dialogParagraph}>
          删除后无法恢复。会话会马上从列表里消失。
        </p>
        <p className={styles.dialogParagraph}>
          <b>删除并整理：</b>立即清理该会话的消息与事件并压缩数据库，期间实例会有短暂写入停顿。
        </p>
        <p className={styles.dialogParagraph}>
          <b>只删除：</b>先把会话从列表隐藏，审计记录保留；后续维护再回收空间。
        </p>
      </Dialog>

      {workspaceOpen ? (
        <>
          <div
            role="separator"
            aria-label="调整工作区宽度"
            aria-orientation="vertical"
            tabIndex={0}
            className={`${styles.workspaceResizer} ${
              workspaceResizing ? styles.workspaceResizing : ""
            }`}
            data-testid="workspace-resizer"
            onPointerDown={beginWorkspaceResize}
            onDoubleClick={() => setWorkspaceWidth(680)}
            onKeyDown={(event) => {
              if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
              event.preventDefault();
              const delta = event.key === "ArrowLeft" ? 16 : -16;
              setWorkspaceWidth((current) => Math.max(
                WORKSPACE_MIN,
                Math.min(
                  maxWorkspaceWidth(rootWidth, railWidth, railOpen),
                  current + delta,
                ),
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
