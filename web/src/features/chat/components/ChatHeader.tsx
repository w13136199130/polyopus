import { Button } from "@/components/ui";
import { CapabilitySummary } from "@/features/capabilities/CapabilitySummary";
import { NotificationBell } from "@/features/notifications/NotificationBell";
import type { AgentRow, Thread } from "@/lib/api/wire";
import { contextHot, contextPercent } from "@/features/chat/context-usage";
import { useChatT } from "@/lib/chatI18n";
import { SessionMenu } from "./SessionMenu";
import styles from "./ChatHeader.module.css";

interface Props {
  thread: Thread | undefined;
  /** Title used when no thread exists yet (welcome state). */
  fallbackTitle?: string;
  agent: AgentRow | undefined;
  modelLabel: string;
  mode?: string;
  activityOpen: boolean;
  activityAvailable: boolean;
  onToggleActivity: () => void;
  dockOpen: boolean;
  onToggleDock: () => void;
  railOpen: boolean;
  onToggleRail: () => void;
  /** Chat column is narrow because the workspace side panel is open. */
  compact?: boolean;
  onShare: (thread: Thread) => void;
  /** Download the conversation (G-CHAT-04): Markdown or JSON, from the server. */
  onExport?: (thread: Thread, format: "markdown" | "json") => void;
  onRename: (thread: Thread) => void;
  onPin: (thread: Thread) => void;
  onBranch: (thread: Thread) => void;
  onDelete: (thread: Thread) => void;
  onUpgrade?: (thread: Thread) => void;
  onOpenSessions: () => void;
  onOpenContext?: () => void;
  /** Live context usage for the header ring (G-CHAT-03). */
  contextUsage?: {
    used: number;
    window: number;
    /** True when no actual request manifest exists for the target turn. */
    estimated?: boolean;
  } | null;
}

function initials(name: string | undefined): string {
  return (name || "P").trim().slice(0, 1).toUpperCase();
}

/**
 * Chat top bar (prototype `.topbar`): expert identity on the left, then the
 * session title with its ⋯ menu, then share / Dock actions on the right.
 */
export function ChatHeader({
  thread, fallbackTitle, agent, modelLabel, mode = "Act", dockOpen,
  activityOpen, activityAvailable, onToggleActivity,
  onToggleDock, railOpen, onToggleRail, compact = false, onShare, onExport,
  onRename, onPin, onBranch, onDelete, onUpgrade, onOpenSessions, onOpenContext,
  contextUsage = null,
}: Props) {
  const ct = useChatT();
  const agentName = agent?.name ?? ct("默认助手");
  const title = thread?.title || fallbackTitle || ct("新对话");
  const contextPct = contextPercent(contextUsage);
  const hot = contextHot(contextPct);
  const estimated = contextUsage?.estimated === true;
  const contextTitle = contextUsage
    ? ct(estimated
      ? "估算上下文用量 {pct}%：{used} / {window} tokens"
      : "上下文用量 {pct}%：{used} / {window} tokens", {
      pct: contextPct,
      used: contextUsage.used.toLocaleString(),
      window: contextUsage.window.toLocaleString(),
    })
    : ct("查看上下文预算与压缩");
  return (
    <header
      className={`${styles.bar} ${compact ? styles.compact : ""}`}
      data-testid="chat-header"
    >
      <Button
        size="sm"
        variant="ghost"
        className={styles.mobileSessions}
        data-testid="mobile-sessions"
        onClick={onOpenSessions}
      >
        {ct("会话")}
      </Button>
      <button
        type="button"
        className={styles.railToggle}
        data-testid="rail-toggle"
        aria-pressed={railOpen}
        aria-label={railOpen ? ct("收起会话列表") : ct("展开会话列表")}
        title={railOpen ? ct("收起会话列表") : ct("展开会话列表")}
        onClick={onToggleRail}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <path d="M9 4v16" />
        </svg>
      </button>
      <div className={styles.titleBlock}>
        <h1 className={styles.title} title={title}>{title}</h1>
        <span className={styles.stateTag}>
          {thread ? ct("当前会话") : ct("新会话")}
        </span>
        {thread?.readOnly ? (
          <span className={styles.stateTag} data-testid="thread-readonly-tag">
            {ct("共享只读")}
          </span>
        ) : thread ? (
          <SessionMenu
            thread={thread}
            variant="header"
            onRename={onRename}
            onPin={onPin}
            onBranch={onBranch}
            onDelete={onDelete}
            onUpgrade={onUpgrade}
            onShare={onShare}
            onExport={onExport}
          />
        ) : null}
      </div>

      <span className={styles.modeTag}>
        <span aria-hidden="true">✦</span> {mode}
      </span>

      <div className={styles.spacer} />

      <div className={styles.who}>
        <span className={styles.avatar} aria-hidden="true">
          {initials(agent?.name)}
        </span>
        <div className={styles.whoText}>
          <span className={styles.whoName} data-testid="chat-agent-chip">
            {agentName}
          </span>
          <span className={styles.whoSub}>
            {ct("{model} · {mode} 模式", {
              model: modelLabel || ct("默认模型"),
              mode,
            })}
          </span>
        </div>
      </div>

      <CapabilitySummary
        agent={agent}
        threadId={thread?.threadId}
        compact
      />

      {thread && onOpenContext ? (
        <Button
          size="sm"
          variant="ghost"
          className={styles.contextBtn}
          data-testid="chat-context-open"
          data-context-percent={contextPct}
          onClick={onOpenContext}
          title={contextTitle}
          aria-label={contextUsage
            ? ct(estimated
              ? "估算上下文用量 {pct}%"
              : "上下文用量 {pct}%", { pct: contextPct })
            : ct("查看上下文预算与压缩")}
        >
          <span className={styles.contextRing} aria-hidden="true">
            <svg viewBox="0 0 24 24">
              <circle cx="12" cy="12" r="9" className={styles.ringTrack} />
              <circle
                cx="12"
                cy="12"
                r="9"
                pathLength={100}
                strokeDasharray={`${contextPct} 100`}
                className={`${styles.ringFill} ${hot ? styles.ringHot : ""}`}
              />
            </svg>
          </span>
          <span>
            {contextUsage
              ? ct(estimated ? "估算 {pct}%" : "上下文 {pct}", {
                pct: `${contextPct}%`,
              })
              : ct("上下文 {pct}", { pct: "" })}
          </span>
        </Button>
      ) : null}

      <NotificationBell />
      {thread && !thread.readOnly ? (
        <button
          type="button"
          className={styles.sessionToggle}
          data-testid="thread-share-open"
          onClick={() => onShare(thread)}
          title={ct("设置会话共享范围")}
          aria-label={ct("设置会话共享范围")}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 16V4m0 0L7 9m5-5 5 5M4 20h16" />
          </svg>
        </button>
      ) : null}
      {activityAvailable ? (
        <button
          type="button"
          className={styles.sessionToggle}
          data-testid="activity-toggle"
          onClick={onToggleActivity}
          aria-pressed={activityOpen}
          aria-label={activityOpen
            ? ct("隐藏会话面板")
            : ct("显示会话面板")}
          title={activityOpen
            ? ct("隐藏会话面板")
            : ct("显示会话面板")}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <rect x="3" y="4" width="18" height="16" rx="2" />
            <path d="M14 4v16" />
            <path d="M16.5 8h2M16.5 12h2M16.5 16h2" />
          </svg>
        </button>
      ) : null}
      <button
        type="button"
        className={styles.sessionToggle}
        data-testid="dock-toggle"
        onClick={onToggleDock}
        aria-pressed={dockOpen}
        aria-label={dockOpen
          ? ct("收起右侧 Dock")
          : ct("打开右侧 Dock（文件/轨迹/终端）")}
        title={dockOpen
          ? ct("收起右侧 Dock")
          : ct("打开右侧 Dock（文件/轨迹/终端）")}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <path d="M15 4v16" />
        </svg>
      </button>
    </header>
  );
}
