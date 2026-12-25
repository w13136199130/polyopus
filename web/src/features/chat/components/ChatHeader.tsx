import { Button } from "@/components/ui";
import { CapabilitySummary } from "@/features/capabilities/CapabilitySummary";
import { NotificationBell } from "@/features/notifications/NotificationBell";
import type { AgentRow, Thread } from "@/lib/api/wire";
import { SessionMenu } from "./SessionMenu";
import styles from "./ChatHeader.module.css";

interface Props {
  thread: Thread | undefined;
  /** Title used when no thread exists yet (welcome state). */
  fallbackTitle?: string;
  agent: AgentRow | undefined;
  modelLabel: string;
  mode?: string;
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
  onToggleDock, railOpen, onToggleRail, compact = false, onShare, onExport,
  onRename, onPin, onBranch, onDelete, onUpgrade, onOpenSessions, onOpenContext,
}: Props) {
  const agentName = agent?.name ?? "默认助手";
  const title = thread?.title || fallbackTitle || "新对话";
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
        会话
      </Button>
      <button
        type="button"
        className={styles.railToggle}
        data-testid="rail-toggle"
        aria-pressed={railOpen}
        aria-label={railOpen ? "收起会话列表" : "展开会话列表"}
        title={railOpen ? "收起会话列表" : "展开会话列表"}
        onClick={onToggleRail}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <path d="M9 4v16" />
        </svg>
      </button>
      <div className={styles.who}>
        <span className={styles.avatar} aria-hidden="true">
          {initials(agent?.name)}
        </span>
        <div className={styles.whoText}>
          <span className={styles.whoName} data-testid="chat-agent-chip">
            {agentName}
          </span>
          <span className={styles.whoSub}>
            {modelLabel || "默认模型"} · {mode} 模式
          </span>
        </div>
      </div>

      <span className={styles.modeTag}>
        <span aria-hidden="true">✦</span> {mode}
      </span>

      <div className={styles.titleBlock}>
        <h1 className={styles.title} title={title}>{title}</h1>
        <span className={styles.stateTag}>
          {thread ? "当前会话" : "新会话"}
        </span>
        {thread?.readOnly ? (
          <span className={styles.stateTag} data-testid="thread-readonly-tag">
            共享只读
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

      <CapabilitySummary
        agent={agent}
        threadId={thread?.threadId}
        compact
      />

      {thread && onOpenContext ? (
        <Button
          size="sm"
          variant="ghost"
          data-testid="chat-context-open"
          onClick={onOpenContext}
          title="查看上下文预算与压缩"
        >
          上下文
        </Button>
      ) : null}

      <div className={styles.spacer} />

      <NotificationBell />
      {thread && !thread.readOnly ? (
        <Button
          size="sm"
          variant="secondary"
          className={styles.shareBtn}
          data-testid="thread-share-open"
          onClick={() => onShare(thread)}
          title="设置会话共享范围"
        >
          ↗ 共享
        </Button>
      ) : null}
      <button
        type="button"
        className={`${styles.dockBtn} ${dockOpen ? styles.dockOn : ""}`}
        data-testid="dock-toggle"
        onClick={onToggleDock}
        aria-pressed={dockOpen}
        title={dockOpen ? "收起右侧 Dock" : "打开右侧 Dock（文件/轨迹/终端）"}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <path d="M15 4v16" />
        </svg>
        <span className={styles.dockLabel}>
          {dockOpen ? "收起 Dock" : "打开 Dock"}
        </span>
      </button>
    </header>
  );
}
