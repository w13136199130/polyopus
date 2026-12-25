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
import type { NotificationRow } from "@/lib/api/wire";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { useTickets } from "@/features/tasks/api";
import { TicketDetailPanel } from "@/features/tasks/components/TicketDetailPanel";
import {
  useMarkAllNotificationsRead,
  useMarkNotificationRead,
  useNotifications,
} from "@/features/notifications/api";
import styles from "./InboxPage.module.css";

import {
  InboxCard, InboxItemDetail, KINDS,
  SearchIcon, attentionSummary, attentionTitle, isAttentionMirror,
  kindLabel, notificationKindLabel,
  type InboxItem, type ItemKind, type Kind,
} from "./InboxParts";

export function InboxPage() {
  const tr = useT();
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
          ? notificationKindLabel(item.notification.kind)
          : kindLabel(item.kind),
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
              ? tr("inbox.toastApproved")
              : tr("inbox.toastDenied"),
          );
          setSelectedKey(itemKey);
        },
        onError: (err) => toast.error(
          err instanceof Error ? err.message : tr("inbox.toastOperationFailed"),
        ),
      },
    );
  }

  function onAnswerQuestion(attentionId: string, text: string) {
    answer.mutate(
      { attentionId, decision: "answer", answer: text },
      {
        onSuccess: () => toast.success(tr("inbox.toastAnswered")),
        onError: (err) => toast.error(
          err instanceof Error ? err.message : tr("inbox.toastAnswerFailed"),
        ),
      },
    );
  }

  function onMarkNotificationRead(row: NotificationRow) {
    markNotificationRead.mutate(row.notificationId, {
      onError: (err) => toast.error(
        err instanceof Error ? err.message : tr("inbox.toastOperationFailed"),
      ),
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
      toast.success(tr("inbox.toastMarkedRead", { n: count }));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : tr("inbox.toastOperationFailed"));
    }
  }

  function refetchAll() {
    void ticketsQuery.refetch();
    void attentionsQuery.refetch();
    void notificationsQuery.refetch();
  }

  return (
    <PageShell
      title={tr("page.inbox.title")}
      subtitle={tr("page.inbox.subtitle")}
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
              {tr("inbox.readAll")}
            </Button>
            <label className={styles.searchBox}>
              <SearchIcon />
              <input
                className={styles.search}
                type="text"
                inputMode="search"
                aria-label={tr("inbox.searchAria")}
                data-testid="inbox-search"
                placeholder={tr("inbox.searchPlaceholder")}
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
                  aria-label={tr("tasks.clearSearchAria")}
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
              aria-label={tr("tasks.sortAria")}
              data-testid="inbox-sort"
              value={sort}
              onChange={(event) =>
                setParam("sort", event.target.value === "newest" ? null : event.target.value)}
            >
              <option value="newest">{tr("inbox.sortNewest")}</option>
              <option value="oldest">{tr("inbox.sortOldest")}</option>
            </select>
            {canSnooze ? (
              <Button
                size="sm"
                variant="outline"
                data-testid="inbox-snooze"
                onClick={() => setSnoozeOpen(true)}
              >
                {tr("inbox.snooze")}
              </Button>
            ) : null}
          </div>
          <div className={styles.kindRow}>
            {KINDS.map(([key, labelKey]) => (
              <Chip
                key={key}
                active={kind === key}
                count={unreadCounts[key] > 0 ? unreadCounts[key] : undefined}
                countTone="alert"
                testId={`inbox-kind-${key}`}
                title={unreadCounts[key] > 0
                  ? tr("inbox.unreadCount", { n: unreadCounts[key] })
                  : undefined}
                onClick={() => setParam("kind", key === "all" ? null : key)}
              >
                {tr(labelKey)}
              </Chip>
            ))}
          </div>
        </div>

        {selectedIds.size > 0 ? (
          <div className={styles.batchBar}>
            <span>{tr("inbox.selectedCount", { n: selectedIds.size })}</span>
            <Button
              size="sm"
              variant="secondary"
              data-testid="inbox-batch-approve"
              disabled={batchAnswer.isPending}
              onClick={() => setPendingDecision("approve")}
            >
              {tr("inbox.batchApprove")}
            </Button>
            <Button
              size="sm"
              variant="danger"
              data-testid="inbox-batch-deny"
              disabled={batchAnswer.isPending}
              onClick={() => setPendingDecision("deny")}
            >
              {tr("inbox.batchDeny")}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setSelectedIds(new Set())}>
              {tr("inbox.clearSelection")}
            </Button>
          </div>
        ) : null}

        {loading && items.length === 0 ? (
          <Loading label={tr("page.inbox.loading")} />
        ) : error && items.length === 0 ? (
          <ErrorState message={tr("page.inbox.loadError")} onRetry={refetchAll} />
        ) : items.length === 0 ? (
          <Empty
            title={tr("page.inbox.emptyTitle")}
            hint={tr("page.inbox.emptyHint")}
          />
        ) : filtered.length === 0 ? (
          <Empty
            title={tr("page.inbox.noMatchTitle")}
            hint={kind === "all"
              ? tr("inbox.noMatchHintAll")
              : tr("inbox.noMatchHintKind", { kind: kindLabel(kind) })}
            action={{
              label: tr("inbox.viewAll"),
              onClick: () => setParam("kind", null),
            }}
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
                  <Empty title={tr("page.inbox.selectTitle")} hint={tr("page.inbox.selectHint")} />
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      <Dialog
        open={pendingDecision !== null}
        onOpenChange={(open) => { if (!open) setPendingDecision(null); }}
        title={pendingDecision === "deny"
          ? tr("inbox.batchTitleDeny")
          : tr("inbox.batchTitleApprove")}
        description={tr("inbox.batchDesc", {
          n: selectedIds.size,
          action: pendingDecision === "deny"
            ? tr("inbox.batchActionDeny")
            : tr("inbox.batchActionApprove"),
        })}
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingDecision(null)}>
              {tr("common.cancel")}
            </Button>
            <Button
              variant={pendingDecision === "deny" ? "danger" : "primary"}
              data-testid="inbox-batch-confirm"
              loading={batchAnswer.isPending}
              disabled={selectedIds.size === 0}
              onClick={() => {
                if (!pendingDecision) return;
                const decision = pendingDecision;
                const ids = [...selectedIds];
                batchAnswer.mutate(
                  { attentionIds: ids, decision },
                  {
                    onSuccess: (result) => {
                      toast.success(tr("inbox.toastBatchDone", {
                        action: decision === "deny"
                          ? tr("inbox.batchActionDeny")
                          : tr("inbox.batchActionApprove"),
                        n: result.count,
                      }));
                      setSelectedIds(new Set());
                    },
                    onError: (err) => {
                      toast.error(
                        err instanceof Error
                          ? err.message
                          : tr("inbox.toastBatchFailed"),
                      );
                    },
                    onSettled: () => setPendingDecision(null),
                  },
                );
              }}
            >
              {pendingDecision === "deny"
                ? tr("inbox.confirmDeny")
                : tr("inbox.confirmApprove")}
            </Button>
          </>
        }
      >
        <p className={styles.formError}>
          {tr("inbox.batchNote")}
        </p>
      </Dialog>

      <Dialog
        open={snoozeOpen}
        onOpenChange={setSnoozeOpen}
        title={tr("inbox.snooze")}
        description={selectedAttention?.payload?.summary
          ? String(selectedAttention.payload.summary)
          : tr("inbox.snoozeDesc")}
        footer={
          <Button variant="ghost" onClick={() => setSnoozeOpen(false)}>
            {tr("common.cancel")}
          </Button>
        }
      >
        <div className={styles.snoozeOptions}>
          {([
            ["inbox.snooze1h", 3600],
            ["inbox.snoozeTomorrow", 86400],
            ["inbox.snoozeWeek", 7 * 86400],
          ] as const).map(([labelKey, seconds]) => {
            const label = tr(labelKey);
            return (
              <Button
                key={labelKey}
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
                        toast.success(tr("inbox.toastSnoozed", { label }));
                      },
                      onError: (err) => toast.error(
                        err instanceof Error
                          ? err.message
                          : tr("inbox.toastOperationFailed"),
                      ),
                    },
                  );
                }}
              >
                {label}
              </Button>
            );
          })}
        </div>
      </Dialog>
    </PageShell>
  );
}
