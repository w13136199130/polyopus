import { useEffect, useMemo, useState } from "react";
import { Button, Dialog } from "@/components/ui";
import type { AgentRow, Thread } from "@/lib/api/wire";
import type { BulkThreadAction } from "../api";
import { chatText, useChatT } from "@/lib/chatI18n";
import { getLocale, useLocale } from "@/lib/i18n";
import styles from "./ThreadManageDialog.module.css";

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  threads: Thread[] | undefined;
  agents: AgentRow[];
  pending?: boolean;
  onAction: (
    action: BulkThreadAction,
    threads: Thread[],
    options?: { compact?: boolean },
  ) => Promise<void>;
}

type Scope = "all" | "active" | "archived";

function timeLabel(ts: number | null): string {
  if (!ts) return "";
  const date = new Date(ts * 1000);
  const now = new Date();
  const locale = getLocale();
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleDateString(locale, { month: "numeric", day: "numeric" });
}

function lastAt(thread: Thread): number {
  return thread.lastMessageAt ?? thread.createdAt ?? 0;
}

/**
 * Scrollable multi-select conversation manager. Selection is tracked by
 * thread id (not DOM rows), so checking items before and after scrolling
 * accumulates into one batch archive / restore / delete action.
 */
export function ThreadManageDialog({
  open,
  onOpenChange,
  threads,
  agents,
  pending = false,
  onAction,
}: Props) {
  const ct = useChatT();
  const locale = useLocale();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState<Scope>("all");
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    if (open) return;
    setSelected(new Set());
    setQuery("");
    setScope("all");
    setConfirmDelete(false);
  }, [open]);

  const agentNames = useMemo(() => {
    const names = new Map<string, string>();
    for (const agent of agents) names.set(agent.agentId, agent.name);
    return names;
  }, [agents]);

  const rows = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return [...(threads ?? [])]
      .filter((thread) => {
        if (scope === "active" && thread.status === "archived") return false;
        if (scope === "archived" && thread.status !== "archived") return false;
        if (!needle) return true;
        const owner = thread.agentId
          ? agentNames.get(thread.agentId) ?? ""
          : chatText("默认助手", undefined, locale);
        return `${thread.title ?? ""} ${thread.preview ?? ""} ${owner}`
          .toLowerCase().includes(needle);
      })
      .sort((left, right) => lastAt(right) - lastAt(left));
  }, [threads, scope, query, agentNames, locale]);

  const rowIds = useMemo(() => rows.map((row) => row.threadId), [rows]);
  const selectedRows = useMemo(
    () => (threads ?? []).filter((thread) => selected.has(thread.threadId)),
    [threads, selected],
  );
  const selectedActive = selectedRows.filter((thread) => thread.status !== "archived");
  const selectedArchived = selectedRows.filter((thread) => thread.status === "archived");
  const allVisibleSelected = rowIds.length > 0
    && rowIds.every((id) => selected.has(id));

  function toggle(threadId: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(threadId)) next.delete(threadId);
      else next.add(threadId);
      return next;
    });
  }

  function toggleAllVisible() {
    setSelected((current) => {
      const next = new Set(current);
      if (allVisibleSelected) {
        for (const id of rowIds) next.delete(id);
      } else {
        for (const id of rowIds) next.add(id);
      }
      return next;
    });
  }

  async function runAction(
    action: BulkThreadAction,
    targets: Thread[],
    options?: { compact?: boolean },
  ) {
    if (!targets.length) return;
    try {
      await onAction(action, targets, options);
      setSelected(new Set());
      setConfirmDelete(false);
    } catch {
      /* keep the selection so the user can retry */
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={ct("管理会话")}
      description={ct("支持滚动多选：勾选后可批量归档、恢复或删除。")}
      width={680}
      footer={
        <Button variant="secondary" onClick={() => onOpenChange(false)}>
          {ct("完成")}
        </Button>
      }
    >
      <div className={styles.toolbar}>
        <input
          className={styles.search}
          type="search"
          placeholder={ct("搜索会话标题、内容或专家")}
          aria-label={ct("搜索会话")}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <div className={styles.scopeTabs} role="tablist" aria-label={ct("会话状态筛选")}>
          {([
            ["all", "全部"],
            ["active", "进行中"],
            ["archived", "已归档"],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={scope === key}
              className={`${styles.scopeTab} ${scope === key ? styles.scopeActive : ""}`}
              onClick={() => setScope(key)}
            >
              {ct(label)}
            </button>
          ))}
        </div>
      </div>

      <div className={styles.bulkBar}>
        <span className={styles.count} data-testid="thread-bulk-count">
          {ct("已选 {selected} / 共 {total} 条", {
            selected: selectedRows.length,
            total: rows.length,
          })}
        </span>
        <Button
          size="sm"
          variant="secondary"
          disabled={!rowIds.length}
          data-testid="thread-bulk-select-all"
          onClick={toggleAllVisible}
        >
          {allVisibleSelected ? ct("取消全选") : ct("全选当前列表")}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={!selectedRows.length}
          onClick={() => setSelected(new Set())}
        >
          {ct("清空")}
        </Button>
        <span className={styles.spacer} />
        <Button
          size="sm"
          variant="outline"
          loading={pending}
          disabled={!selectedActive.length || pending}
          data-testid="thread-bulk-archive"
          onClick={() => void runAction("archive", selectedActive)}
        >
          {ct("归档")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          loading={pending}
          disabled={!selectedArchived.length || pending}
          data-testid="thread-bulk-unarchive"
          onClick={() => void runAction("unarchive", selectedArchived)}
        >
          {ct("恢复")}
        </Button>
        <Button
          size="sm"
          variant="danger"
          disabled={!selectedRows.length || pending}
          data-testid="thread-bulk-delete"
          onClick={() => setConfirmDelete(true)}
        >
          {ct("删除")}
        </Button>
      </div>

      {confirmDelete ? (
        <div className={styles.confirm} data-testid="thread-bulk-confirm">
          <div className={styles.confirmText}>
            <b>{ct("确认删除选中的 {n} 个会话？", { n: selectedRows.length })}</b>
            <span>
              {ct("只删除：从列表隐藏并保留审计/消息；删除并整理：立即清理消息与事件并压缩数据库。")}
            </span>
          </div>
          <span className={styles.spacer} />
          <Button
            size="sm"
            variant="secondary"
            onClick={() => setConfirmDelete(false)}
          >
            {ct("取消")}
          </Button>
          <Button
            size="sm"
            variant="danger"
            loading={pending}
            data-testid="thread-bulk-confirm-delete"
            onClick={() => void runAction("delete", selectedRows, { compact: false })}
          >
            {ct("只删除")}
          </Button>
          <Button
            size="sm"
            variant="danger"
            loading={pending}
            data-testid="thread-bulk-confirm-compact"
            onClick={() => void runAction("delete", selectedRows, { compact: true })}
          >
            {ct("删除并整理")}
          </Button>
        </div>
      ) : null}

      <div className={styles.list} data-testid="thread-manage-list">
        {rows.length === 0 ? (
          <p className={styles.empty}>{ct("没有匹配的会话。")}</p>
        ) : rows.map((thread) => {
          const checked = selected.has(thread.threadId);
          const expertName = thread.agentId
            ? agentNames.get(thread.agentId) ?? ct("已删除专家")
            : ct("默认助手");
          return (
            <label
              key={thread.threadId}
              className={`${styles.row} ${checked ? styles.rowChecked : ""}`}
              data-testid="thread-manage-row"
            >
              <input
                type="checkbox"
                checked={checked}
                aria-label={ct("选择会话 {title}", {
                  title: thread.title || ct("未命名会话"),
                })}
                onChange={() => toggle(thread.threadId)}
              />
              <span className={styles.rowMain}>
                <span className={styles.rowTitle}>
                  <b>{thread.title || ct("未命名会话")}</b>
                  {thread.status === "archived" ? (
                    <span className={styles.archivedTag}>{ct("已归档")}</span>
                  ) : null}
                </span>
                <small className={styles.preview}>
                  {thread.preview || ct("还没有消息")}
                </small>
              </span>
              <span className={styles.rowSide}>
                <span>{expertName}</span>
                <small>{timeLabel(thread.lastMessageAt ?? thread.createdAt)}</small>
              </span>
            </label>
          );
        })}
      </div>
    </Dialog>
  );
}
