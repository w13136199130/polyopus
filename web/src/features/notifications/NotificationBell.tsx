/** Top-bar notification entry with unread badge (V1-10). */

import { useState } from "react";
import { useNavigate } from "react-router";
import { getLocale } from "@/lib/i18n";
import { useOperationsT } from "@/lib/operationsI18n";
import type { NotificationRow } from "@/lib/api/wire";
import { pendingInbox, useAttentions } from "@/lib/api/hooks";
import { useToast } from "@/components/ui";
import {
  useMarkAllNotificationsRead,
  useMarkNotificationRead,
  useNotifications,
} from "./api";
import styles from "./NotificationBell.module.css";

function timeOf(row: NotificationRow): string {
  return new Date(row.createdAt * 1000).toLocaleString(
    getLocale() === "en-US" ? "en-US" : "zh-CN",
  );
}

export function NotificationBell() {
  const ct = useOperationsT();
  const [open, setOpen] = useState(false);
  const navigate = useNavigate();
  const toast = useToast();
  const query = useNotifications();
  const markRead = useMarkNotificationRead();
  const markAll = useMarkAllNotificationsRead();
  const attentions = useAttentions();
  const pending = pendingInbox(attentions.data?.items).length;
  const unread = query.data?.unreadCount ?? 0;
  const items = query.data?.items ?? [];

  function openItem(row: NotificationRow) {
    if (!row.readAt) {
      markRead.mutate(row.notificationId, {
        onError: (err) => toast.error(
          ct("标记已读失败：{error}", {
            error: err instanceof Error ? err.message : ct("请稍后重试"),
          }),
        ),
      });
    }
    setOpen(false);
    if (row.link) navigate(row.link);
  }

  return (
    <div className={styles.wrap}>
      <button
        type="button"
        className={styles.trigger}
        data-testid="notification-bell"
        aria-label={unread > 0
          ? ct("通知，{n} 条未读", { n: unread })
          : ct("通知")}
        title={ct("通知")}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9" />
          <path d="M13.7 21a2 2 0 0 1-3.4 0" />
        </svg>
        {unread > 0 ? (
          <span className={styles.badge} data-testid="notification-badge">
            {unread > 99 ? "99+" : unread}
          </span>
        ) : null}
      </button>
      {open ? (
        <div className={styles.panel} role="dialog" aria-label={ct("通知列表")}>
          <button
            type="button"
            className={styles.inboxLink}
            data-testid="bell-inbox"
            onClick={() => {
              setOpen(false);
              navigate("/tasks?bucket=attention");
            }}
          >
            <span>{ct("待我决定")}</span>
            <b className={`${styles.inboxCount} ${pending ? styles.inboxCountHot : ""}`}>
              {pending}
            </b>
            <span className={styles.inboxGo}>{ct("去处理 →")}</span>
          </button>
          <div className={styles.head}>
            <span>{ct("{n} 条未读", { n: unread })}</span>
            <button
              type="button"
              data-testid="notification-read-all"
              disabled={unread === 0 || markAll.isPending}
              onClick={() => markAll.mutate(undefined, {
                onError: (err) => toast.error(err instanceof Error ? err.message : ct("操作失败")),
              })}
            >
              {ct("全部已读")}
            </button>
          </div>
          {query.isLoading ? <div className={styles.empty}>{ct("载入通知…")}</div> : null}
          {!query.isLoading && items.length === 0 ? (
            <div className={styles.empty}>{ct("暂无通知")}</div>
          ) : null}
          {items.map((row) => (
            <button
              key={row.notificationId}
              type="button"
              data-testid="notification-item"
              className={`${styles.item} ${row.readAt ? "" : styles.unread}`}
              onClick={() => openItem(row)}
            >
              <strong>{row.title}</strong>
              {row.body ? <span>{row.body}</span> : null}
              <span>{timeOf(row)}</span>
            </button>
          ))}
          <button
            type="button"
            className={styles.allLink}
            data-testid="notification-open-page"
            onClick={() => {
              setOpen(false);
              navigate("/notifications");
            }}
          >
            {ct("查看全部通知")}
          </button>
        </div>
      ) : null}
    </div>
  );
}
