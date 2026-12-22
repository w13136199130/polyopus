/** Inbox card, detail view and formatting helpers. */

import { useState } from "react";
import { Button } from "@/components/ui";
import type { AttentionItem, NotificationRow, TicketRow } from "@/lib/api/wire";
import { approvalQuestion, formatSummary } from "@/features/tasks/format";
import styles from "./InboxPage.module.css";

export type Kind =
  | "all"
  | "todo"
  | "approval"
  | "question"
  | "blocked"
  | "failed"
  | "message"
  | "resolved";

export type ItemKind = "approval" | "question" | "blocked" | "failed" | "message";

export const KINDS: Array<[Kind, string]> = [
  ["all", "全部"],
  ["todo", "待办"],
  ["approval", "审批"],
  ["question", "提问"],
  ["blocked", "受阻"],
  ["failed", "失败"],
  ["message", "消息"],
  ["resolved", "已处理"],
];

export const KIND_LABEL: Record<string, string> = {
  approval: "审批",
  question: "提问",
  blocked: "受阻",
  failed: "失败",
  message: "消息",
};

export const KIND_GLYPH: Record<ItemKind, string> = {
  approval: "审",
  question: "问",
  blocked: "阻",
  failed: "败",
  message: "信",
};

export const NOTIFICATION_KIND_LABEL: Record<string, string> = {
  task: "任务消息",
  cloud: "云操作",
  export: "导出结果",
  system: "系统消息",
};

export const DECISION_LABEL: Record<string, string> = {
  approved: "已批准",
  approved_session: "已批准（本会话）",
  denied: "已拒绝",
  expired: "已过期",
  answered: "已回答",
};

export interface InboxItem {
  key: string;
  source: "attention" | "notification";
  kind: ItemKind;
  pending: boolean;
  title: string;
  summary: string;
  createdAt: number;
  activityAt: number;
  resolvedAt: number | null;
  unread: boolean;
  readOnly: boolean;
  ticketId: string | null;
  threadId: string | null;
  attention?: AttentionItem;
  notification?: NotificationRow;
  ticket?: TicketRow;
}

export function payloadString(attention: AttentionItem, key: string): string {
  const value = attention.payload?.[key];
  return typeof value === "string" ? value : "";
}

export function attentionSummary(
  attention: AttentionItem,
  ticket: TicketRow | undefined,
): string {
  const raw = payloadString(attention, "summary");
  if (attention.status === "pending") {
    if (attention.kind === "approval") return approvalQuestion(attention);
    if (attention.kind === "question") return raw || "需要你回答一个问题";
    return raw || "需要你处理";
  }
  if (attention.kind === "question") {
    const answer = payloadString(attention, "answer");
    return answer ? `你的回答：${answer}` : raw;
  }
  if (attention.status === "expired") return raw || "审批已过期";
  if (attention.status === "dismissed") return raw || "已随任务结束而取消";
  if (ticket?.summary) return formatSummary(ticket.summary, true);
  return raw || "已处理";
}

export function attentionTitle(
  attention: AttentionItem,
  ticket: TicketRow | undefined,
): string {
  if (ticket) return ticket.title;
  const raw = payloadString(attention, "summary");
  if (raw) return raw;
  if (attention.kind === "question") return "对话提问";
  if (attention.kind === "approval") return "需要审批";
  return "任务异常提醒";
}

export function itemStatus(item: InboxItem): [string, string] {
  if (item.source === "notification") {
    return item.unread ? ["未读", styles.statusUnread] : ["已读", styles.statusNeutral];
  }
  if (item.pending) return ["待处理", styles.statusPending];
  const attention = item.attention;
  if (attention?.status === "expired") return ["已过期", styles.statusNeutral];
  if (attention?.status === "dismissed") return ["已取消", styles.statusNeutral];
  if (attention?.kind === "question") return ["已回答", styles.statusDone];
  const label = attention?.decision ? DECISION_LABEL[attention.decision] : "";
  if (label) {
    return [
      label,
      attention?.decision === "denied" ? styles.statusDanger : styles.statusDone,
    ];
  }
  return ["已处理", styles.statusDone];
}

export function isAttentionMirror(row: NotificationRow): boolean {
  if (row.kind !== "task") return false;
  return row.title.startsWith("需要审批：") || row.title.startsWith("需要你回答：");
}

export function relativeTime(ts: number): string {
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (seconds < 60) return "刚刚";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`;
  if (seconds < 86400 * 7) return `${Math.floor(seconds / 86400)} 天前`;
  return new Date(ts * 1000).toLocaleDateString("zh-CN", {
    month: "numeric",
    day: "numeric",
  });
}

export function fullTime(ts: number | null | undefined): string {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function shortTicket(ticketId: string): string {
  return `#${ticketId.replace(/^tk_/, "").slice(0, 6).toUpperCase()}`;
}

export function SearchIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.4" />
      <path d="m10.5 10.5 3 3" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

export interface CardProps {
  item: InboxItem;
  selected: boolean;
  canWrite: boolean;
  selectable: boolean;
  checked: boolean;
  busy: boolean;
  onSelect: () => void;
  onToggleSelect: (checked: boolean) => void;
  onAnswer: (attentionId: string, decision: "approve" | "deny") => void;
  onAnswerQuestion: (attentionId: string, text: string) => void;
  onMarkNotificationRead: (row: NotificationRow) => void;
}

export function InboxCard({
  item,
  selected,
  canWrite,
  selectable,
  checked,
  busy,
  onSelect,
  onToggleSelect,
  onAnswer,
  onAnswerQuestion,
  onMarkNotificationRead,
}: CardProps) {
  const [answerDraft, setAnswerDraft] = useState("");
  const [statusLabel, statusClass] = itemStatus(item);
  const canAct = canWrite && item.pending && !item.readOnly;
  const toneClass =
    item.kind === "approval" || item.kind === "question"
      ? styles.cardAttention
      : item.kind === "message"
        ? styles.cardMessage
        : styles.cardWarning;
  const actor = item.ticket?.actor?.name;
  const sourceName = item.ticket?.sourceName;

  return (
    <article
      className={[
        styles.card,
        toneClass,
        selected ? styles.selected : "",
        selectable ? styles.cardSelectable : "",
        item.pending ? "" : styles.cardResolved,
      ].filter(Boolean).join(" ")}
      data-testid={item.ticketId ? "ticket-row" : "inbox-row"}
      data-ticket-id={item.ticketId ?? undefined}
      data-inbox-kind={item.kind}
      role="button"
      tabIndex={0}
      aria-current={selected ? "true" : undefined}
      onClick={onSelect}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onSelect();
        }
      }}
    >
      {selectable ? (
        <label
          className={styles.selectBox}
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <input
            type="checkbox"
            aria-label={`选择 ${item.title}`}
            data-testid="inbox-select"
            checked={checked}
            onChange={(event) => onToggleSelect(event.target.checked)}
          />
        </label>
      ) : null}

      <div className={styles.cardTop}>
        <span className={`${styles.kindTag} ${styles[`kind_${item.kind}`]}`}>
          <i aria-hidden="true">{KIND_GLYPH[item.kind]}</i>
          {item.kind === "message" && item.notification
            ? (NOTIFICATION_KIND_LABEL[item.notification.kind] ?? "消息")
            : KIND_LABEL[item.kind]}
        </span>
        <span className={`${styles.statusTag} ${statusClass}`}>{statusLabel}</span>
        {item.unread ? (
          <span
            className={styles.unreadDot}
            data-testid="attention-unread"
            aria-label="未读"
          />
        ) : null}
        <span className={styles.spacer} />
        <span className={styles.time}>{relativeTime(item.activityAt)}</span>
      </div>

      <div className={styles.title}>{item.title}</div>
      {item.summary ? <div className={styles.summary}>{item.summary}</div> : null}

      {sourceName || actor || item.ticketId ? (
        <div className={styles.meta}>
          {sourceName ? <span className={styles.metaChip}>{sourceName}</span> : null}
          {actor ? <span>发起人 {actor}</span> : null}
          {item.ticketId ? (
            <span className={styles.metaRef}>{shortTicket(item.ticketId)}</span>
          ) : null}
        </div>
      ) : null}

      {item.source === "attention" && canAct && item.kind === "approval" && item.attention ? (
        <div
          className={styles.cardActions}
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <Button
            size="sm"
            variant="outline"
            data-testid="card-deny"
            disabled={busy}
            onClick={() => onAnswer(item.attention!.attentionId, "deny")}
          >
            拒绝
          </Button>
          <Button
            size="sm"
            data-testid="card-approve"
            disabled={busy}
            onClick={() => onAnswer(item.attention!.attentionId, "approve")}
          >
            允许
          </Button>
        </div>
      ) : null}

      {item.source === "attention" && canAct && item.kind === "question" && item.attention ? (
        <form
          className={styles.answerRow}
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
          onSubmit={(event) => {
            event.preventDefault();
            const text = answerDraft.trim();
            if (!text || !item.attention) return;
            onAnswerQuestion(item.attention.attentionId, text);
            setAnswerDraft("");
          }}
        >
          <input
            className={styles.answerInput}
            aria-label="回答提问"
            placeholder="输入回答…"
            value={answerDraft}
            disabled={busy}
            onChange={(event) => setAnswerDraft(event.target.value)}
          />
          <Button
            size="sm"
            type="submit"
            data-testid="attention-answer-submit"
            disabled={!answerDraft.trim() || busy}
            loading={busy}
          >
            提交
          </Button>
        </form>
      ) : null}

      {item.source === "notification" && item.notification ? (
        <div
          className={styles.cardActions}
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          {item.unread ? (
            <Button
              size="sm"
              variant="ghost"
              data-testid="inbox-notification-read"
              onClick={() => onMarkNotificationRead(item.notification!)}
            >
              标为已读
            </Button>
          ) : null}
          <span className={styles.openHint}>查看详情 →</span>
        </div>
      ) : null}
    </article>
  );
}

export interface DetailProps {
  item: InboxItem;
  canWrite: boolean;
  busy: boolean;
  onAnswer: (attentionId: string, decision: "approve" | "deny") => void;
  onAnswerQuestion: (attentionId: string, text: string) => void;
  onMarkNotificationRead: (row: NotificationRow) => void;
  onOpenLink: (link: string) => void;
  onBack: () => void;
}

export function InboxItemDetail({
  item,
  canWrite,
  busy,
  onAnswer,
  onAnswerQuestion,
  onMarkNotificationRead,
  onOpenLink,
  onBack,
}: DetailProps) {
  const [answerDraft, setAnswerDraft] = useState("");
  const [statusLabel, statusClass] = itemStatus(item);
  const canAct = canWrite && item.pending && !item.readOnly;
  const attention = item.attention;
  const notification = item.notification;
  const answer = attention ? payloadString(attention, "answer") : "";
  const link = notification?.link
    ?? (item.threadId ? `/chat?threadId=${encodeURIComponent(item.threadId)}` : null);

  return (
    <div className={styles.detail} data-testid="inbox-detail">
      <div className={styles.detailHero}>
        <Button
          size="sm"
          variant="ghost"
          className={styles.backButton}
          onClick={onBack}
        >
          ← 返回
        </Button>
        <div className={styles.detailTopRow}>
          <span className={`${styles.kindTag} ${styles[`kind_${item.kind}`]}`}>
            <i aria-hidden="true">{KIND_GLYPH[item.kind]}</i>
            {item.kind === "message" && notification
              ? (NOTIFICATION_KIND_LABEL[notification.kind] ?? "消息")
              : KIND_LABEL[item.kind]}
          </span>
          <span className={`${styles.statusTag} ${statusClass}`}>{statusLabel}</span>
        </div>
        <h2>{item.title}</h2>
        <div className={styles.detailMeta}>
          <span>创建于 {fullTime(item.createdAt)}</span>
          {item.resolvedAt ? <span>处理于 {fullTime(item.resolvedAt)}</span> : null}
          {item.ticketId ? <span>{shortTicket(item.ticketId)}</span> : null}
        </div>
      </div>

      <div className={styles.detailCard}>
        <div className={styles.detailLabel}>
          {item.source === "notification" ? "消息内容" : "详情"}
        </div>
        <p className={styles.detailBody}>{item.summary || "（无附加说明）"}</p>
        {answer ? (
          <div className={styles.answerHistory}>
            <div className={styles.detailLabel}>你的回答</div>
            <p>{answer}</p>
          </div>
        ) : null}
        {notification && (notification.readAt !== null || link) ? (
          <div className={styles.detailCardFooter}>
            {notification && !notification.readAt ? (
              <Button
                size="sm"
                variant="outline"
                data-testid="inbox-detail-mark-read"
                onClick={() => onMarkNotificationRead(notification)}
              >
                标为已读
              </Button>
            ) : null}
            {link ? (
              <Button
                size="sm"
                variant="secondary"
                onClick={() => onOpenLink(link)}
              >
                {notification ? "打开关联" : "打开对话"}
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>

      {item.source === "attention" && canAct && attention?.kind === "approval" ? (
        <div className={styles.detailActions}>
          <Button
            variant="outline"
            disabled={busy}
            onClick={() => onAnswer(attention.attentionId, "deny")}
          >
            拒绝
          </Button>
          <Button
            disabled={busy}
            onClick={() => onAnswer(attention.attentionId, "approve")}
          >
            允许
          </Button>
        </div>
      ) : null}

      {item.source === "attention" && canAct && attention?.kind === "question" ? (
        <form
          className={styles.detailAnswer}
          onSubmit={(event) => {
            event.preventDefault();
            const text = answerDraft.trim();
            if (!text || !attention) return;
            onAnswerQuestion(attention.attentionId, text);
            setAnswerDraft("");
          }}
        >
          <textarea
            rows={3}
            aria-label="回答提问"
            placeholder="输入你的回答，提交后会继续对话…"
            value={answerDraft}
            disabled={busy}
            onChange={(event) => setAnswerDraft(event.target.value)}
          />
          <div className={styles.detailActions}>
            <Button
              type="submit"
              disabled={!answerDraft.trim() || busy}
              loading={busy}
            >
              提交回答
            </Button>
          </div>
        </form>
      ) : null}

      {!notification && link ? (
        <div className={styles.detailActions}>
          <Button size="sm" variant="secondary" onClick={() => onOpenLink(link)}>
            打开对话
          </Button>
        </div>
      ) : null}
    </div>
  );
}

