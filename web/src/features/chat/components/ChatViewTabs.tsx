import { useEffect, useRef, useState } from "react";
import { useChatT } from "@/lib/chatI18n";
import styles from "./ChatViewTabs.module.css";

export type ChatView = "chat" | "trace";

export function ChatViewTabs({
  view, onViewChange, onOpenContext, onOpenFiles, onOpenWorkspace,
  onOpenTerminal, onOpenFullTrace,
}: {
  view: ChatView;
  onViewChange: (view: ChatView) => void;
  onOpenContext: () => void;
  onOpenFiles: () => void;
  onOpenWorkspace: () => void;
  onOpenTerminal: () => void;
  onOpenFullTrace: () => void;
}) {
  const ct = useChatT();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!menuOpen) return;
    function onPointer(event: PointerEvent) {
      if (!menuRef.current?.contains(event.target as Node)) setMenuOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setMenuOpen(false);
    }
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  const action = (run: () => void) => {
    run();
    setMenuOpen(false);
  };

  return (
    <div className={styles.bar} data-testid="chat-view-tabs">
      <div className={styles.tabs} role="tablist" aria-label={ct("会话视图")}>
        <button
          type="button"
          role="tab"
          aria-selected={view === "chat"}
          className={`${styles.tab} ${view === "chat" ? styles.tabOn : ""}`}
          data-testid="chat-view-chat"
          onClick={() => onViewChange("chat")}
        >
          {ct("对话")}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={view === "trace"}
          className={`${styles.tab} ${view === "trace" ? styles.tabOn : ""}`}
          data-testid="chat-view-trace"
          onClick={() => onViewChange("trace")}
        >
          {ct("轨迹")}
        </button>
      </div>
      <div className={styles.moreWrap} ref={menuRef}>
        <button
          type="button"
          className={styles.moreButton}
          data-testid="chat-more-views"
          aria-label={ct("更多会话视图")}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          title={ct("更多会话视图")}
          onClick={() => setMenuOpen((open) => !open)}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M5 12h.01M12 12h.01M19 12h.01" />
          </svg>
        </button>
        {menuOpen ? (
          <div className={styles.menu} role="menu" aria-label={ct("更多会话视图")}>
            <button type="button" role="menuitem" onClick={() => action(onOpenContext)}>
              {ct("上下文预算")}
            </button>
            <button type="button" role="menuitem" onClick={() => action(onOpenFiles)}>
              {ct("会话文件")}
            </button>
            <button type="button" role="menuitem" onClick={() => action(onOpenWorkspace)}>
              {ct("工作区")}
            </button>
            <button type="button" role="menuitem" onClick={() => action(onOpenTerminal)}>
              {ct("终端")}
            </button>
            <button type="button" role="menuitem" onClick={() => action(onOpenFullTrace)}>
              {ct("完整轨迹")}
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}
