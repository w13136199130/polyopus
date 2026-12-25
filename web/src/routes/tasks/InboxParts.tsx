/** Inbox card, detail view and formatting helpers. */

import { useState } from "react";
import { Button } from "@/components/ui";
import type { AttentionItem, NotificationRow, TicketRow } from "@/lib/api/wire";
import { approvalQuestion, formatSummary } from "@/features/tasks/format";
import { getLocale, t, useT, type MessageKey } from "@/lib/i18n";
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

export const KINDS: Array<[Kind, MessageKey]> = [
  ["all", "inbox.kind.all"],
  ["todo", "inbox.kind.todo"],
  ["approval", "inbox.kind.approval"],
  ["question", "inbox.kind.question"],
  ["blocked", "inbox.kind.blocked"],
  ["failed", "inbox.kind.failed"],
  ["message", "inbox.kind.message"],
  ["resolved", "inbox.kind.resolved"],
];

export const KIND_LABEL: Record<string, MessageKey> = {
  approval: "inbox.kind.approval",
  question: "inbox.kind.question",
  blocked: "inbox.kind.blocked",
  failed: "inbox.kind.failed",
  message: "inbox.kind.message",
};

export const KIND_GLYPH: Record<ItemKind, MessageKey> = {
  approval: "inbox.glyph.approval",
  question: "inbox.glyph.question",
  blocked: "inbox.glyph.blocked",
  failed: "inbox.glyph.failed",
  message: "inbox.glyph.message",
};

export const NOTIFICATION_KIND_LABEL: Record<string, MessageKey> = {
  task: "inbox.notif.task",
  cloud: "inbox.notif.cloud",
  export: "inbox.notif.export",
  system: "inbox.notif.system",
};

export const DECISION_LABEL: Record<string, MessageKey> = {
  approved: "inbox.decision.approved",
  approved_session: "inbox.decision.approved_session",
  denied: "inbox.decision.denied",
  expired: "inbox.decision.expired",
  answered: "inbox.decision.answered",
};

export function kindLabel(kind: string): string {
  const key = KIND_LABEL[kind];
  return key ? t(key, getLocale()) : kind;
}

export function notificationKindLabel(kind: string): string {
  const key = NOTIFICATION_KIND_LABEL[kind];
  return key ? t(key, getLocale()) : t("inbox.kind.message", getLocale());
}

export function kindGlyph(kind: ItemKind): string {
  return t(KIND_GLYPH[kind], getLocale());
}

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
  const locale = getLocale();
  const raw = payloadString(attention, "summary");
  if (attention.status === "pending") {
    if (attention.kind === "approval") return approvalQuestion(attention);
    if (attention.kind === "question") {
      return raw || t("inbox.summary.questionDefault", locale);
    }
    return raw || t("inbox.summary.needAction", locale);
  }
  if (attention.kind === "question") {
    const answer = payloadString(attention, "answer");
    return answer ? t("inbox.summary.answerPrefix", locale, { answer }) : raw;
  }
  if (attention.status === "expired") {
    return raw || t("inbox.summary.approvalExpired", locale);
  }
  if (attention.status === "dismissed") {
    return raw || t("inbox.summary.dismissed", locale);
  }
  if (ticket?.summary) return formatSummary(ticket.summary, true);
  return raw || t("inbox.summary.processed", locale);
}

export function attentionTitle(
  attention: AttentionItem,
  ticket: TicketRow | undefined,
): string {
  if (ticket) return ticket.title;
  const raw = payloadString(attention, "summary");
  if (raw) return raw;
  const locale = getLocale();
  if (attention.kind === "question") return t("inbox.title.question", locale);
  if (attention.kind === "approval") return t("inbox.title.approval", locale);
  return t("inbox.title.failed", locale);
}

export function itemStatus(item: InboxItem): [string, string] {
  const locale = getLocale();
  if (item.source === "notification") {
    return item.unread
      ? [t("inbox.state.unread", locale), styles.statusUnread]
      : [t("inbox.state.read", locale), styles.statusNeutral];
  }
  if (item.pending) return [t("inbox.state.pending", locale), styles.statusPending];
  const attention = item.attention;
  if (attention?.status === "expired") {
    return [t("inbox.state.expired", locale), styles.statusNeutral];
  }
  if (attention?.status === "dismissed") {
    return [t("inbox.state.cancelled", locale), styles.statusNeutral];
  }
  if (attention?.kind === "question") {
    return [t("inbox.state.answered", locale), styles.statusDone];
  }
  const decisionKey = attention?.decision ? DECISION_LABEL[attention.decision] : undefined;
  if (decisionKey) {
    return [
      t(decisionKey, locale),
      attention?.decision === "denied" ? styles.statusDanger : styles.statusDone,
    ];
  }
  return [t("inbox.state.processed", locale), styles.statusDone];
}

export function isAttentionMirror(row: NotificationRow): boolean {
  if (row.kind !== "task") return false;
  return row.title.startsWith("需要审批：") || row.title.startsWith("需要你回答：");
}

export function relativeTime(ts: number): string {
  const locale = getLocale();
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (seconds < 60) return t("tasks.time.justNow", locale);
  if (seconds < 3600) {
    return t("tasks.time.minutes", locale, { n: Math.floor(seconds / 60) });
  }
  if (seconds < 86400) {
    return t("tasks.time.hours", locale, { n: Math.floor(seconds / 3600) });
  }
  if (seconds < 86400 * 7) {
    return t("tasks.time.days", locale, { n: Math.floor(seconds / 86400) });
  }
  return new Date(ts * 1000).toLocaleDateString(locale, {
    month: "numeric",
    day: "numeric",
  });
}

export function fullTime(ts: number | null | undefined): string {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString(getLocale(), {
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
  const tr = useT();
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
            aria-label={tr("inbox.selectItem", { title: item.title })}
            data-testid="inbox-select"
            checked={checked}
            onChange={(event) => onToggleSelect(event.target.checked)}
          />
        </label>
      ) : null}

      <div className={styles.cardTop}>
        <span className={`${styles.kindTag} ${styles[`kind_${item.kind}`]}`}>
          <i aria-hidden="true">{kindGlyph(item.kind)}</i>
          {item.kind === "message" && item.notification
            ? notificationKindLabel(item.notification.kind)
            : kindLabel(item.kind)}
        </span>
        <span className={`${styles.statusTag} ${statusClass}`}>{statusLabel}</span>
        {item.unread ? (
          <span
            className={styles.unreadDot}
            data-testid="attention-unread"
            aria-label={tr("tasks.unread")}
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
          {actor ? <span>{tr("inbox.requester", { actor })}</span> : null}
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
            {tr("tasks.deny")}
          </Button>
          <Button
            size="sm"
            data-testid="card-approve"
            disabled={busy}
            onClick={() => onAnswer(item.attention!.attentionId, "approve")}
          >
            {tr("tasks.approve")}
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
            aria-label={tr("tasks.answerAria")}
            placeholder={tr("tasks.answerPlaceholder")}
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
            {tr("tasks.submit")}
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
              {tr("inbox.markRead")}
            </Button>
          ) : null}
          <span className={styles.openHint}>{tr("inbox.openHint")}</span>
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
  const tr = useT();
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
          {tr("inbox.back")}
        </Button>
        <div className={styles.detailTopRow}>
          <span className={`${styles.kindTag} ${styles[`kind_${item.kind}`]}`}>
            <i aria-hidden="true">{kindGlyph(item.kind)}</i>
            {item.kind === "message" && notification
              ? notificationKindLabel(notification.kind)
              : kindLabel(item.kind)}
          </span>
          <span className={`${styles.statusTag} ${statusClass}`}>{statusLabel}</span>
        </div>
        <h2>{item.title}</h2>
        <div className={styles.detailMeta}>
          <span>{tr("inbox.createdAt", { time: fullTime(item.createdAt) })}</span>
          {item.resolvedAt ? (
            <span>{tr("inbox.resolvedAt", { time: fullTime(item.resolvedAt) })}</span>
          ) : null}
          {item.ticketId ? <span>{shortTicket(item.ticketId)}</span> : null}
        </div>
      </div>

      <div className={styles.detailCard}>
        <div className={styles.detailLabel}>
          {item.source === "notification"
            ? tr("inbox.messageContent")
            : tr("inbox.detail")}
        </div>
        <p className={styles.detailBody}>{item.summary || tr("inbox.noSummary")}</p>
        {answer ? (
          <div className={styles.answerHistory}>
            <div className={styles.detailLabel}>{tr("inbox.yourAnswer")}</div>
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
                {tr("inbox.markRead")}
              </Button>
            ) : null}
            {link ? (
              <Button
                size="sm"
                variant="secondary"
                onClick={() => onOpenLink(link)}
              >
                {notification ? tr("inbox.openRelated") : tr("inbox.openChat")}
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
            {tr("tasks.deny")}
          </Button>
          <Button
            disabled={busy}
            onClick={() => onAnswer(attention.attentionId, "approve")}
          >
            {tr("tasks.approve")}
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
            aria-label={tr("tasks.answerAria")}
            placeholder={tr("inbox.answerDetailPlaceholder")}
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
              {tr("inbox.submitAnswer")}
            </Button>
          </div>
        </form>
      ) : null}

      {!notification && link ? (
        <div className={styles.detailActions}>
          <Button size="sm" variant="secondary" onClick={() => onOpenLink(link)}>
            {tr("inbox.openChat")}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

