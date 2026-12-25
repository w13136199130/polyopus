import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { Thread } from "@/lib/api/wire";
import { useChatT } from "@/lib/chatI18n";
import styles from "./SessionMenu.module.css";

export interface SessionMenuProps {
  thread: Thread;
  onRename: (thread: Thread) => void;
  onPin: (thread: Thread) => void;
  onBranch: (thread: Thread) => void;
  onDelete: (thread: Thread) => void;
  /** D-12: explicit upgrade to the expert's latest published version. */
  onUpgrade?: (thread: Thread) => void;
  /** "rail" hides the share entry; the header owns sharing. */
  variant?: "rail" | "header";
  onShare?: (thread: Thread) => void;
  /** Download the conversation (Markdown or JSON), built on the server. */
  onExport?: (thread: Thread, format: "markdown" | "json") => void;
}

/**
 * The ⋯ menu shared by the session rail and the chat header
 * (prototype: 重命名 / 置顶 / 创建分支 / 删除会话 / 分享 / 导出).
 *
 * Rendered through a portal with fixed coordinates so an overflowing rail
 * cannot clip it. Closes on outside click, Escape, scroll and resize.
 */
export function SessionMenu({
  thread, onRename, onPin, onBranch, onDelete, onUpgrade, variant = "rail",
  onShare, onExport,
}: SessionMenuProps) {
  const ct = useChatT();
  const trigger = useRef<HTMLButtonElement | null>(null);
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const showShare = variant === "header" && Boolean(onShare);
  const showUpgrade = Boolean(thread.agentId && onUpgrade);
  const showExport = Boolean(onExport);

  useEffect(() => {
    if (!pos) return;
    function close(event: MouseEvent) {
      if (!(event.target as HTMLElement).closest("[data-session-menu]")) {
        setPos(null);
      }
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setPos(null);
    }
    function onScroll() {
      setPos(null);
    }
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", onScroll);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", onScroll);
    };
  }, [pos]);

  function open(event: React.MouseEvent) {
    event.stopPropagation();
    const rect = trigger.current?.getBoundingClientRect();
    if (!rect) return;
    const width = 188;
    const height = 176 + (showShare ? 36 : 0) + (showUpgrade ? 36 : 0)
      + (showExport ? 72 : 0);
    setPos({
      x: Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8)),
      y: Math.max(8, Math.min(rect.bottom + 4, window.innerHeight - height - 8)),
    });
  }

  function run(action: (thread: Thread) => void) {
    setPos(null);
    action(thread);
  }

  return (
    <>
      <button
        ref={trigger}
        type="button"
        className={styles.trigger}
        aria-label={ct("会话操作")}
        aria-haspopup="menu"
        aria-expanded={pos !== null}
        data-testid="thread-menu"
        onClick={open}
      >
        <svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="12" cy="5" r="1.7" />
          <circle cx="12" cy="12" r="1.7" />
          <circle cx="12" cy="19" r="1.7" />
        </svg>
      </button>
      {pos
        ? createPortal(
            <div
              className={styles.menu}
              role="menu"
              data-session-menu
              style={{ left: pos.x, top: pos.y }}
            >
              <button type="button" role="menuitem" onClick={() => run(onRename)}>
                {ct("重命名")}
              </button>
              <button type="button" role="menuitem" onClick={() => run(onPin)}>
                {thread.pinned ? ct("取消置顶") : ct("置顶")}
              </button>
              <button type="button" role="menuitem" onClick={() => run(onBranch)}>
                {ct("创建分支")}
              </button>
              {showUpgrade ? (
                <button
                  type="button"
                  role="menuitem"
                  data-testid="thread-menu-upgrade"
                  onClick={() => run(onUpgrade!)}
                >
                  {ct("升级到最新版本")}
                </button>
              ) : null}
              {showShare && onShare ? (
                <button type="button" role="menuitem" onClick={() => run(onShare)}>
                  {ct("分享链接")}
                </button>
              ) : null}
              {showExport && onExport ? (
                <>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="thread-menu-export-md"
                    onClick={() => run((target) => onExport(target, "markdown"))}
                  >
                    {ct("导出对话 (Markdown)")}
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="thread-menu-export-json"
                    onClick={() => run((target) => onExport(target, "json"))}
                  >
                    {ct("导出对话 (JSON)")}
                  </button>
                </>
              ) : null}
              <div className={styles.sep} />
              <button
                type="button"
                role="menuitem"
                className={styles.danger}
                onClick={() => run(onDelete)}
              >
                {ct("删除会话")}
              </button>
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
