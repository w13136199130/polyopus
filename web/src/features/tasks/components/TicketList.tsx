import { useState } from "react";
import { Button, Empty, ErrorState, Loading } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { pendingInbox, useAnswerAttention, useAttentions } from "@/lib/api/hooks";
import { getLocale, t, useT } from "@/lib/i18n";
import type { AttentionItem, TicketRow } from "@/lib/api/wire";
import {
  approvalQuestion,
  canWriteTicket,
  fmtCost,
  formatSummary,
  isSharedReadOnlyTicket,
} from "../format";
import styles from "./TicketList.module.css";

interface Props {
  rows: TicketRow[];
  loading: boolean;
  error: boolean;
  selectedId: string | null;
  onOpen: (ticketId: string) => void;
  onCreate: () => void;
  creating: boolean;
  onRetry: () => void;
  /** Inbox bulk mode: approval rows get a checkbox. */
  selectable?: boolean;
  selectedAttentionIds?: Set<string>;
  onToggleSelect?: (attentionId: string, checked: boolean) => void;
  onAnswerQuestion?: (attentionId: string, answer: string) => void;
  questionBusy?: boolean;
}

const SOURCE_TAG: Record<string, string> = {
  github: "GH", feishu: "FS", lark: "FS", email: "EM",
  schedule: "CR", webhook: "WB", rss: "RS",
};

function sourceTag(kind: string | null | undefined): string {
  if (!kind) return t("tasks.manual", getLocale());
  return SOURCE_TAG[kind] ?? kind.slice(0, 2).toUpperCase();
}

export function timeAgo(ts: number): string {
  const locale = getLocale();
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (seconds < 60) return t("tasks.time.justNow", locale);
  if (seconds < 3600) {
    return t("tasks.time.minutes", locale, { n: Math.floor(seconds / 60) });
  }
  if (seconds < 86400) {
    return t("tasks.time.hours", locale, { n: Math.floor(seconds / 3600) });
  }
  return t("tasks.time.days", locale, { n: Math.floor(seconds / 86400) });
}

function shortRef(ticketId: string): string {
  return `#${ticketId.replace(/^tk_/, "").slice(0, 4).toUpperCase()}`;
}

function stateTag(bucket: string): [string, string] {
  const locale = getLocale();
  if (bucket === "attention") return [t("tasks.bucket.attention", locale), styles.tagRed];
  if (bucket === "running") return [t("tasks.bucket.running", locale), styles.tagGreen];
  if (bucket === "done") return [t("tasks.bucket.done", locale), styles.tagGreen];
  return [t("tasks.bucket.queued", locale), styles.tagNeutral];
}

function TicketCard({
  row, attention, selected, canWrite, readOnly, busy, onAnswer, onOpen,
  selectable, selectedAttentionIds, onToggleSelect,
  onAnswerQuestion, questionBusy,
}: {
  row: TicketRow;
  attention: AttentionItem | undefined;
  selected: boolean;
  canWrite: boolean;
  readOnly: boolean;
  busy: boolean;
  onAnswer: (attentionId: string, decision: "approve" | "deny") => void;
  onOpen: (ticketId: string) => void;
  selectable?: boolean;
  selectedAttentionIds?: Set<string>;
  onToggleSelect?: (attentionId: string, checked: boolean) => void;
  onAnswerQuestion?: (attentionId: string, answer: string) => void;
  questionBusy?: boolean;
}) {
  const tr = useT();
  const [label, tone] = stateTag(row.bucket);
  const [answerDraft, setAnswerDraft] = useState("");
  const actor = row.actor?.name ?? tr("tasks.system");
  return (
    <div
      className={[
        styles.card,
        styles[`card_${row.bucket}`] ?? "",
        selectable && attention?.kind === "approval" && canWrite && !attention.readOnly
          ? styles.cardSelectable : "",
        selected ? styles.selected : "",
      ].filter(Boolean).join(" ")}
      data-testid="ticket-row"
      data-ticket-id={row.ticketId}
      role="button"
      tabIndex={0}
      aria-current={selected ? "true" : undefined}
      onClick={() => onOpen(row.ticketId)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onOpen(row.ticketId);
        }
      }}
    >
      {selectable && attention?.kind === "approval" && canWrite && !attention.readOnly ? (
        <label
          className={styles.selectBox}
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <input
            type="checkbox"
            aria-label={tr("tasks.selectTicket", { title: row.title })}
            data-testid="inbox-select"
            checked={selectedAttentionIds?.has(attention.attentionId) ?? false}
            onChange={(event) => onToggleSelect?.(attention.attentionId, event.target.checked)}
          />
        </label>
      ) : null}
      <div className={styles.top}>
        <span className={styles.source}>
          {attention && !attention.readAt ? (
            <span className={styles.unreadDot} data-testid="attention-unread" aria-label={tr("tasks.unread")} />
          ) : null}
          <span className={styles.sourceTag}>{sourceTag(row.sourceKind)}</span>
          <span className={styles.ref} title={row.ticketId}>
            {shortRef(row.ticketId)}
          </span>
          {row.sourceName ? (
            <span className={styles.sourceName} title={row.sourceName}>
              · {row.sourceName}
            </span>
          ) : null}
        </span>
        <span className={styles.spacer} />
        <span className={styles.time}>{timeAgo(row.createdAt)}</span>
      </div>

      <div className={styles.title}>{row.title}</div>

      <div className={styles.meta}>
        <span className={styles.avatar}>{(actor[0] ?? "?").toUpperCase()}</span>
        <span className={styles.actor}>{actor}</span>
        <span className={styles.executor}>{row.executor === "builtin" ? tr("tasks.builtinShort") : (row.executor ?? tr("tasks.builtinShort"))}</span>
        <span className={`${styles.tag} ${tone}`}>{label}</span>
        {readOnly ? (
          <span className={styles.tag} data-testid="ticket-readonly-tag">
            {tr("tasks.sharedReadOnly")}
          </span>
        ) : null}
      </div>

      {attention ? (
        <div
          className={styles.question}
          onClick={(event) => event.stopPropagation()}
        >
          <span className={styles.warn} aria-hidden="true">⚠</span>
          <span className={styles.questionText}>
            {approvalQuestion(attention)}
          </span>
          <span className={styles.acts}>
            {attention.kind === "approval" ? (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="card-deny"
                  disabled={!canWrite || busy || Boolean(attention.readOnly)}
                  onClick={() => onAnswer(attention.attentionId, "deny")}
                >
                  {tr("tasks.deny")}
                </Button>
                <Button
                  size="sm"
                  data-testid="card-approve"
                  disabled={!canWrite || busy || Boolean(attention.readOnly)}
                  onClick={() => onAnswer(attention.attentionId, "approve")}
                >
                  {tr("tasks.approve")}
                </Button>
              </>
            ) : attention.kind === "question" ? (
              <>
                <input
                  className={styles.answerInput}
                  aria-label={tr("tasks.answerAria")}
                  placeholder={tr("tasks.answerPlaceholder")}
                  value={answerDraft}
                  disabled={!canWrite || busy || Boolean(attention.readOnly)}
                  onClick={(event) => event.stopPropagation()}
                  onChange={(event) => setAnswerDraft(event.target.value)}
                />
                <Button
                  size="sm"
                  data-testid="attention-answer-submit"
                  disabled={!canWrite || !answerDraft.trim() || questionBusy || Boolean(attention.readOnly)}
                  onClick={() => onAnswerQuestion?.(attention.attentionId, answerDraft.trim())}
                >
                  {tr("tasks.submit")}
                </Button>
              </>
            ) : (
              <Button size="sm" variant="outline" onClick={() => onOpen(row.ticketId)}>
                {tr("tasks.viewDetails")}
              </Button>
            )}
          </span>
        </div>
      ) : null}

      {!attention && row.bucket === "attention" ? (
        <div className={styles.question} onClick={(event) => event.stopPropagation()}>
          <span className={styles.warn} aria-hidden="true">⚠</span>
          <span className={styles.questionText}>{tr("tasks.waitingDecision")}</span>
          <span className={styles.acts}>
            <Button size="sm" variant="outline" onClick={() => onOpen(row.ticketId)}>
              {tr("tasks.review")}
            </Button>
          </span>
        </div>
      ) : null}

      {!attention && row.bucket === "running" ? (
        <>
          <div className={styles.progress}>
            <i style={{ width: `${row.progress ?? 0}%` }} />
          </div>
          <div className={styles.foot}>
            <span>{formatSummary(row.summary) || tr("tasks.running")}</span>
            <span className={styles.spacer} />
            <span>{fmtCost(row.costMicros)}</span>
          </div>
        </>
      ) : null}

      {!attention && row.bucket !== "running" ? (
        <div className={styles.foot}>
          <span>
            {formatSummary(row.summary, row.bucket === "done")
              || (row.bucket === "done"
                ? tr("tasks.ended")
                : row.bucket === "queued"
                  ? tr("tasks.waitingToRun")
                  : tr("tasks.waitingYourDecision"))}
          </span>
          <span className={styles.spacer} />
          {row.costMicros ? <span>{fmtCost(row.costMicros)}</span> : null}
        </div>
      ) : null}
    </div>
  );
}

/**
 * Middle column of the tasks page (prototype `.task-list`): cards only —
 * tabs/search/filters live in the page shell, detail is the right pane.
 */
export function TicketList({
  rows, loading, error, selectedId, onOpen, onCreate, creating, onRetry,
  selectable = false, selectedAttentionIds, onToggleSelect,
  onAnswerQuestion, questionBusy,
}: Props) {
  const tr = useT();
  const { user } = useSession();
  const canTicket = useCan("ticket:write");
  const canAttention = useCan("attention:write");
  const canWrite = canTicket && canAttention;
  const userId = user?.userId;
  const isAdmin = Boolean(user?.permissions?.includes("*"));
  const attentionsQuery = useAttentions();
  const answer = useAnswerAttention();
  const pending = pendingInbox(attentionsQuery.data?.items);
  const attentionOf = (row: TicketRow) =>
    pending.find((item) => item.ticketId === row.ticketId);

  if (loading && rows.length === 0) return <Loading label={tr("tasks.loading")} />;
  if (error) return <ErrorState message={tr("tasks.loadError")} onRetry={onRetry} />;
  if (rows.length === 0) {
    return (
      <Empty
        title={tr("tasks.noMatchTitle")}
        hint={tr("tasks.noMatchHint")}
        action={{
          label: creating ? tr("tasks.creating") : tr("tasks.new"),
          onClick: onCreate,
        }}
      />
    );
  }

  return (
    <div className={styles.list}>
      {rows.map((row) => (
        <TicketCard
          key={row.ticketId}
          row={row}
          attention={attentionOf(row)}
          selected={row.ticketId === selectedId}
          canWrite={canWrite && canWriteTicket(row, userId, isAdmin)}
          readOnly={isSharedReadOnlyTicket(row, userId)}
          busy={answer.isPending}
          onAnswer={(attentionId, decision) =>
            answer.mutate({ attentionId, decision })}
          onOpen={onOpen}
          selectable={selectable}
          selectedAttentionIds={selectedAttentionIds}
          onToggleSelect={onToggleSelect}
          onAnswerQuestion={onAnswerQuestion}
          questionBusy={questionBusy}
        />
      ))}
    </div>
  );
}
