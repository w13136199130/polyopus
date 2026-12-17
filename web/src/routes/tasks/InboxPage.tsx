/**
 * 收件箱: unified inbox for attention items (approval / question / blocked /
 * failed) and in-app notifications. Resolved attentions remain visible as
 * history instead of disappearing after a decision.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { Button, Chip, Dialog, Empty, ErrorState, Loading, useToast } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import {
  useAnswerAttention,
  useAnswerBatchAttention,
  useInboxAttentions,
  useMarkAllAttentionsRead,
  useMarkAttentionRead,
  useSnoozeAttention,
} from "@/lib/api/hooks";
import type { AttentionItem, NotificationRow, TicketRow } from "@/lib/api/wire";
import { PageShell } from "@/layouts/PageShell";
import { useTickets } from "@/features/tasks/api";
import { TicketDetailPanel } from "@/features/tasks/components/TicketDetailPanel";
import { approvalQuestion, formatSummary } from "@/features/tasks/format";
import {
  useMarkAllNotificationsRead,
  useMarkNotificationRead,
  useNotifications,
} from "@/features/notifications/api";
import styles from "./InboxPage.module.css";

type Kind =
  | "all"
  | "todo"
  | "approval"
  | "question"
  | "blocked"
  | "failed"
  | "message"
  | "resolved";

type ItemKind = "approval" | "question" | "blocked" | "failed" | "message";

const KINDS: Array<[Kind, string]> = [
  ["all", "全部"],
  ["todo", "待办"],
  ["approval", "审批"],
  ["question", "提问"],
  ["blocked", "受阻"],
  ["failed", "失败"],
  ["message", "消息"],
  ["resolved", "已处理"],
];

const KIND_LABEL: Record<string, string> = {
  approval: "审批",
  question: "提问",
  blocked: "受阻",
  failed: "失败",
  message: "消息",
};

const KIND_GLYPH: Record<ItemKind, string> = {
  approval: "审",
  question: "问",
  blocked: "阻",
  failed: "败",
  message: "信",
};

const NOTIFICATION_KIND_LABEL: Record<string, string> = {
  task: "任务消息",
  cloud: "云操作",
  export: "导出结果",
  system: "系统消息",
};

const DECISION_LABEL: Record<string, string> = {
  approved: "已批准",
  approved_session: "已批准（本会话）",
  denied: "已拒绝",
  expired: "已过期",
  answered: "已回答",
};

interface InboxItem {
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

function payloadString(attention: AttentionItem, key: string): string {
  const value = attention.payload?.[key];
  return typeof value === "string" ? value : "";
}

function attentionSummary(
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

function attentionTitle(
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

function itemStatus(item: InboxItem): [string, string] {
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

function isAttentionMirror(row: NotificationRow): boolean {
  if (row.kind !== "task") return false;
  return row.title.startsWith("需要审批：") || row.title.startsWith("需要你回答：");
}

function relativeTime(ts: number): string {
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

function fullTime(ts: number | null | undefined): string {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function shortTicket(ticketId: string): string {
  return `#${ticketId.replace(/^tk_/, "").slice(0, 6).toUpperCase()}`;
}

function SearchIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.4" />
      <path d="m10.5 10.5 3 3" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

interface CardProps {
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

function InboxCard({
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

interface DetailProps {
  item: InboxItem;
  canWrite: boolean;
  busy: boolean;
  onAnswer: (attentionId: string, decision: "approve" | "deny") => void;
  onAnswerQuestion: (attentionId: string, text: string) => void;
  onMarkNotificationRead: (row: NotificationRow) => void;
  onOpenLink: (link: string) => void;
  onBack: () => void;
}

function InboxItemDetail({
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

export function InboxPage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const ticketsQuery = useTickets();
  const attentionsQuery = useInboxAttentions();
  const notificationsQuery = useNotifications({ limit: 100 });
  const batchAnswer = useAnswerBatchAttention();
  const answer = useAnswerAttention();
  const markRead = useMarkAttentionRead();
  const markAllRead = useMarkAllAttentionsRead();
  const markNotificationRead = useMarkNotificationRead();
  const markAllNotificationsRead = useMarkAllNotificationsRead();
  const snooze = useSnoozeAttention();
  const canWrite = useCan("attention:write");
  const toast = useToast();

  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [pendingDecision, setPendingDecision] = useState<"approve" | "deny" | null>(null);
  const [snoozeOpen, setSnoozeOpen] = useState(false);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  const kindParam = params.get("kind");
  const kind: Kind = (KINDS.map(([key]) => key) as string[]).includes(kindParam ?? "")
    ? (kindParam as Kind)
    : "all";
  const query = params.get("q") ?? "";
  const sort = params.get("sort") === "oldest" ? "oldest" : "newest";
  const ticketParam = params.get("ticketId");
  const [searchValue, setSearchValue] = useState(query);
  const composingRef = useRef(false);

  useEffect(() => {
    if (!composingRef.current) setSearchValue(query);
  }, [query]);

  const tickets = useMemo(
    () => ticketsQuery.data?.items ?? [],
    [ticketsQuery.data],
  );
  const ticketMap = useMemo(
    () => new Map(tickets.map((ticket) => [ticket.ticketId, ticket])),
    [tickets],
  );

  const items = useMemo<InboxItem[]>(() => {
    const out: InboxItem[] = [];
    for (const attention of attentionsQuery.data?.items ?? []) {
      const ticket = attention.ticketId ? ticketMap.get(attention.ticketId) : undefined;
      const pending = attention.status === "pending";
      const resolvedAt = attention.resolvedAt ?? null;
      const itemKind: ItemKind = (["approval", "question", "blocked", "failed"] as const)
        .includes(attention.kind as never)
        ? (attention.kind as ItemKind)
        : "approval";
      out.push({
        key: `attention:${attention.attentionId}`,
        source: "attention",
        kind: itemKind,
        pending,
        title: attentionTitle(attention, ticket),
        summary: attentionSummary(attention, ticket),
        createdAt: attention.createdAt,
        activityAt: resolvedAt ?? attention.createdAt,
        resolvedAt,
        unread: pending && !attention.readAt && !attention.readOnly,
        readOnly: Boolean(attention.readOnly),
        ticketId: attention.ticketId,
        threadId: attention.threadId ?? null,
        attention,
        ticket,
      });
    }
    for (const notification of notificationsQuery.data?.items ?? []) {
      if (isAttentionMirror(notification)) continue;
      out.push({
        key: `notification:${notification.notificationId}`,
        source: "notification",
        kind: "message",
        pending: false,
        title: notification.title,
        summary: notification.body ?? "",
        createdAt: notification.createdAt,
        activityAt: notification.createdAt,
        resolvedAt: null,
        unread: !notification.readAt,
        readOnly: false,
        ticketId: null,
        threadId: null,
        notification,
      });
    }
    return out;
  }, [attentionsQuery.data, notificationsQuery.data, ticketMap]);

  const unreadCounts = useMemo(() => {
    const next: Record<Kind, number> = {
      all: 0,
      todo: 0,
      approval: 0,
      question: 0,
      blocked: 0,
      failed: 0,
      message: 0,
      resolved: 0,
    };
    for (const item of items) {
      if (!item.unread) continue;
      next.all += 1;
      if (item.source === "notification") {
        next.message += 1;
        continue;
      }
      if (item.pending) next.todo += 1;
      if (item.kind !== "message") next[item.kind] += 1;
    }
    return next;
  }, [items]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matches = items.filter((item) => {
      if (kind === "todo" && !(item.source === "attention" && item.pending)) return false;
      if (kind === "resolved" && !(item.source === "attention" && !item.pending)) {
        return false;
      }
      if (kind === "message" && item.source !== "notification") return false;
      if (
        kind === "approval"
        || kind === "question"
        || kind === "blocked"
        || kind === "failed"
      ) {
        if (item.source !== "attention" || item.kind !== kind) return false;
      }
      if (!needle) return true;
      return [
        item.title,
        item.summary,
        item.ticketId ?? "",
        item.ticket?.sourceName ?? "",
        item.ticket?.actor?.name ?? "",
        item.kind === "message" && item.notification
          ? NOTIFICATION_KIND_LABEL[item.notification.kind] ?? ""
          : KIND_LABEL[item.kind] ?? "",
      ].join(" ").toLowerCase().includes(needle);
    });
    return [...matches].sort((left, right) => {
      if (sort === "newest") {
        if (left.pending !== right.pending) return left.pending ? -1 : 1;
        return right.activityAt - left.activityAt;
      }
      return left.activityAt - right.activityAt;
    });
  }, [items, kind, query, sort]);

  const selected = useMemo(() => {
    if (ticketParam) {
      const linked = filtered.find((item) => item.ticketId === ticketParam);
      if (linked) return linked;
    }
    if (selectedKey) {
      const chosen = filtered.find((item) => item.key === selectedKey);
      if (chosen) return chosen;
    }
    return filtered[0] ?? null;
  }, [filtered, ticketParam, selectedKey]);

  const selectedAttention =
    selected?.source === "attention" && selected.attention?.status === "pending"
      ? selected.attention
      : undefined;
  const canSnooze = Boolean(
    selectedAttention && canWrite && !selectedAttention.readOnly,
  );
  const unreadAttentions = items.filter(
    (item) => item.source === "attention" && item.pending && item.unread,
  ).length;
  const unreadNotifications = items.filter(
    (item) => item.source === "notification" && item.unread,
  ).length;
  const unreadTotal = unreadAttentions + unreadNotifications;
  const loading =
    ticketsQuery.isLoading || attentionsQuery.isLoading || notificationsQuery.isLoading;
  const error =
    ticketsQuery.isError || attentionsQuery.isError || notificationsQuery.isError;
  const markingAll = markAllRead.isPending || markAllNotificationsRead.isPending;

  function setParam(key: string, value: string | null) {
    const next = new URLSearchParams(params);
    if (value === null) next.delete(key);
    else next.set(key, value);
    setParams(next, { replace: true });
  }

  function selectItem(item: InboxItem) {
    setSelectedKey(item.key);
    if (item.ticketId) {
      if (ticketParam !== item.ticketId) setParam("ticketId", item.ticketId);
    } else if (ticketParam) {
      setParam("ticketId", null);
    }
    if (
      item.source === "attention"
      && item.attention
      && item.pending
      && item.unread
      && canWrite
    ) {
      markRead.mutate(item.attention.attentionId);
    }
    if (item.source === "notification" && item.notification && !item.notification.readAt) {
      markNotificationRead.mutate(item.notification.notificationId);
    }
  }

  function onAnswer(
    attentionId: string,
    decision: "approve" | "deny",
    itemKey: string,
  ) {
    answer.mutate(
      { attentionId, decision },
      {
        onSuccess: () => {
          toast.success(
            decision === "approve"
              ? "已批准，记录已保留在「已处理」"
              : "已拒绝，记录已保留在「已处理」",
          );
          setSelectedKey(itemKey);
        },
        onError: (err) => toast.error(err instanceof Error ? err.message : "操作失败"),
      },
    );
  }

  function onAnswerQuestion(attentionId: string, text: string) {
    answer.mutate(
      { attentionId, decision: "answer", answer: text },
      {
        onSuccess: () => toast.success("已回答，记录已保留在「已处理」"),
        onError: (err) => toast.error(err instanceof Error ? err.message : "回答失败"),
      },
    );
  }

  function onMarkNotificationRead(row: NotificationRow) {
    markNotificationRead.mutate(row.notificationId, {
      onError: (err) => toast.error(err instanceof Error ? err.message : "操作失败"),
    });
  }

  async function markEverythingRead() {
    try {
      let count = 0;
      if (unreadAttentions > 0) {
        const result = await markAllRead.mutateAsync();
        count += result.updated;
      }
      if (unreadNotifications > 0) {
        const result = await markAllNotificationsRead.mutateAsync();
        count += result.updated;
      }
      toast.success(`已标记 ${count} 条为已读`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "操作失败");
    }
  }

  function refetchAll() {
    void ticketsQuery.refetch();
    void attentionsQuery.refetch();
    void notificationsQuery.refetch();
  }

  return (
    <PageShell
      title="收件箱"
      subtitle="审批、提问、待办与消息统一汇总；处理后的记录仍会保留，可随时回看。"
    >
      <div className={styles.page}>
        <div className={styles.toolbar} data-testid="inbox-filters">
          <div className={styles.topRow}>
            <Button
              size="sm"
              variant="outline"
              data-testid="inbox-read-all"
              disabled={unreadTotal === 0 || markingAll}
              loading={markingAll}
              onClick={() => void markEverythingRead()}
            >
              全部已读
            </Button>
            <label className={styles.searchBox}>
              <SearchIcon />
              <input
                className={styles.search}
                type="text"
                inputMode="search"
                aria-label="搜索收件箱"
                data-testid="inbox-search"
                placeholder="搜索标题、内容、发起人或来源"
                value={searchValue}
                onChange={(event) => {
                  const value = event.target.value;
                  setSearchValue(value);
                  if (!composingRef.current) setParam("q", value || null);
                }}
                onCompositionStart={() => {
                  composingRef.current = true;
                }}
                onCompositionEnd={(event) => {
                  composingRef.current = false;
                  const value = event.currentTarget.value;
                  setSearchValue(value);
                  setParam("q", value || null);
                }}
              />
              {searchValue ? (
                <button
                  type="button"
                  className={styles.clearSearch}
                  aria-label="清除搜索"
                  onClick={() => {
                    setSearchValue("");
                    setParam("q", null);
                  }}
                >
                  ×
                </button>
              ) : null}
            </label>
            <select
              className={styles.sort}
              aria-label="排序"
              data-testid="inbox-sort"
              value={sort}
              onChange={(event) =>
                setParam("sort", event.target.value === "newest" ? null : event.target.value)}
            >
              <option value="newest">最新优先</option>
              <option value="oldest">最早优先</option>
            </select>
            {canSnooze ? (
              <Button
                size="sm"
                variant="outline"
                data-testid="inbox-snooze"
                onClick={() => setSnoozeOpen(true)}
              >
                稍后提醒
              </Button>
            ) : null}
          </div>
          <div className={styles.kindRow}>
            {KINDS.map(([key, label]) => (
              <Chip
                key={key}
                active={kind === key}
                count={unreadCounts[key] > 0 ? unreadCounts[key] : undefined}
                countTone="alert"
                testId={`inbox-kind-${key}`}
                title={unreadCounts[key] > 0 ? `${unreadCounts[key]} 条未读` : undefined}
                onClick={() => setParam("kind", key === "all" ? null : key)}
              >
                {label}
              </Chip>
            ))}
          </div>
        </div>

        {selectedIds.size > 0 ? (
          <div className={styles.batchBar}>
            <span>已选 {selectedIds.size} 项审批</span>
            <Button
              size="sm"
              variant="secondary"
              data-testid="inbox-batch-approve"
              disabled={batchAnswer.isPending}
              onClick={() => setPendingDecision("approve")}
            >
              批量批准
            </Button>
            <Button
              size="sm"
              variant="danger"
              data-testid="inbox-batch-deny"
              disabled={batchAnswer.isPending}
              onClick={() => setPendingDecision("deny")}
            >
              批量拒绝
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setSelectedIds(new Set())}>
              取消选择
            </Button>
          </div>
        ) : null}

        {loading && items.length === 0 ? (
          <Loading label="载入收件箱…" />
        ) : error && items.length === 0 ? (
          <ErrorState message="收件箱加载失败" onRetry={refetchAll} />
        ) : items.length === 0 ? (
          <Empty
            title="收件箱是空的"
            hint="审批、提问、待办提醒和系统消息都会汇总在这里；处理后的记录也会保留。"
          />
        ) : filtered.length === 0 ? (
          <Empty
            title="没有匹配的消息"
            hint={kind === "all" ? "换个关键词试试。" : `当前分类「${KINDS.find(([k]) => k === kind)?.[1] ?? ""}」下暂无记录。`}
            action={{ label: "查看全部", onClick: () => setParam("kind", null) }}
          />
        ) : (
          <div className={`${styles.split} ${ticketParam || selectedKey ? styles.mobileDetail : ""}`}>
            <div className={styles.listPane}>
              <div className={styles.list}>
                {filtered.map((item) => {
                  const attention = item.attention;
                  const selectable = Boolean(
                    item.source === "attention"
                    && item.pending
                    && item.kind === "approval"
                    && canWrite
                    && !item.readOnly
                    && attention,
                  );
                  return (
                    <InboxCard
                      key={item.key}
                      item={item}
                      selected={selected?.key === item.key}
                      canWrite={canWrite}
                      selectable={selectable}
                      checked={Boolean(
                        attention && selectedIds.has(attention.attentionId),
                      )}
                      busy={answer.isPending}
                      onSelect={() => selectItem(item)}
                      onToggleSelect={(checked) => {
                        if (!attention) return;
                        setSelectedIds((current) => {
                          const next = new Set(current);
                          if (checked) next.add(attention.attentionId);
                          else next.delete(attention.attentionId);
                          return next;
                        });
                      }}
                      onAnswer={(attentionId, decision) =>
                        onAnswer(attentionId, decision, item.key)}
                      onAnswerQuestion={onAnswerQuestion}
                      onMarkNotificationRead={onMarkNotificationRead}
                    />
                  );
                })}
              </div>
            </div>
            <div className={styles.detailPane}>
              {selected?.source === "attention" && selected.ticketId ? (
                <TicketDetailPanel
                  ticketId={selected.ticketId}
                  onBack={() => {
                    setParam("ticketId", null);
                    setSelectedKey(null);
                  }}
                  onDeleted={() => {
                    setParam("ticketId", null);
                    setSelectedKey(null);
                    refetchAll();
                  }}
                />
              ) : selected ? (
                <InboxItemDetail
                  item={selected}
                  canWrite={canWrite}
                  busy={answer.isPending}
                  onAnswer={(attentionId, decision) =>
                    onAnswer(attentionId, decision, selected.key)}
                  onAnswerQuestion={onAnswerQuestion}
                  onMarkNotificationRead={onMarkNotificationRead}
                  onOpenLink={(link) => navigate(link)}
                  onBack={() => {
                    setSelectedKey(null);
                    setParam("ticketId", null);
                  }}
                />
              ) : (
                <div className={styles.emptyDetail}>
                  <Empty title="选择一条消息" hint="左侧的消息、审批和提醒会在这里展开。" />
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      <Dialog
        open={pendingDecision !== null}
        onOpenChange={(open) => { if (!open) setPendingDecision(null); }}
        title={pendingDecision === "deny" ? "批量拒绝审批" : "批量批准审批"}
        description={`将对已选的 ${selectedIds.size} 项审批执行${
          pendingDecision === "deny" ? "拒绝" : "批准"
        }；处理后的记录会保留在收件箱历史中。`}
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingDecision(null)}>取消</Button>
            <Button
              variant={pendingDecision === "deny" ? "danger" : "primary"}
              data-testid="inbox-batch-confirm"
              loading={batchAnswer.isPending}
              disabled={selectedIds.size === 0}
              onClick={() => {
                if (!pendingDecision) return;
                const ids = [...selectedIds];
                batchAnswer.mutate(
                  { attentionIds: ids, decision: pendingDecision },
                  {
                    onSuccess: (result) => {
                      toast.success(`已${pendingDecision === "deny" ? "拒绝" : "批准"} ${result.count} 项审批`);
                      setSelectedIds(new Set());
                    },
                    onError: (err) => {
                      toast.error(err instanceof Error ? err.message : "批量处理失败");
                    },
                    onSettled: () => setPendingDecision(null),
                  },
                );
              }}
            >
              确认{pendingDecision === "deny" ? "拒绝" : "批准"}
            </Button>
          </>
        }
      >
        <p className={styles.formError}>
          未选中的审批不会被处理；已过期的审批会按拒绝处理。后端要求所选审批属于同一工具与风险等级。
        </p>
      </Dialog>

      <Dialog
        open={snoozeOpen}
        onOpenChange={setSnoozeOpen}
        title="稍后提醒"
        description={selectedAttention?.payload?.summary
          ? String(selectedAttention.payload.summary)
          : "把这条待办暂时移出收件箱，到期后会重新出现。"}
        footer={<Button variant="ghost" onClick={() => setSnoozeOpen(false)}>取消</Button>}
      >
        <div className={styles.snoozeOptions}>
          {([
            ["1 小时后", 3600],
            ["明天", 86400],
            ["一周后", 7 * 86400],
          ] as const).map(([label, seconds]) => (
            <Button
              key={label}
              size="sm"
              variant="outline"
              data-testid={`inbox-snooze-${seconds}`}
              loading={snooze.isPending}
              onClick={() => {
                if (!selectedAttention) return;
                snooze.mutate(
                  {
                    attentionId: selectedAttention.attentionId,
                    until: Math.floor(Date.now() / 1000) + seconds,
                  },
                  {
                    onSuccess: () => {
                      setSnoozeOpen(false);
                      toast.success(`已稍后提醒（${label}）`);
                    },
                    onError: (err) => toast.error(err instanceof Error ? err.message : "操作失败"),
                  },
                );
              }}
            >
              {label}
            </Button>
          ))}
        </div>
      </Dialog>
    </PageShell>
  );
}
