import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Dialog, Empty, ErrorState, Loading, useToast } from "@/components/ui";
import { workspace } from "@/lib/api/endpoints";
import { getLocale, t, useT, type MessageKey } from "@/lib/i18n";
import { pendingInbox, useAnswerAttention, useAttentions } from "@/lib/api/hooks";
import { ApprovalCard } from "@/components/attention/ApprovalCard";
import { MarkdownView } from "@/components/markdown/MarkdownView";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import {
  useAddBudget,
  useDeleteTicket,
  useReassignTicket,
  useRerunTicket,
  useStopTicket,
  useTicketDetail,
  useTicketTimeline,
  useUpdateTicket,
} from "../api";
import type { TicketArtifact, TicketTimelineItem } from "@/lib/api/wire";
import {
  canWriteTicket,
  fmtCost,
  formatFact,
  formatSummary,
  isSharedReadOnlyTicket,
} from "../format";
import { timeAgo } from "./TicketList";
import styles from "./TicketDetailPanel.module.css";

interface Props {
  ticketId: string | null;
  onBack?: () => void;
  onDeleted?: () => void;
}

const BUCKET_META: Record<string, [MessageKey, string]> = {
  attention: ["tasks.bucket.attention", styles.tagRed],
  running: ["tasks.bucket.running", styles.tagGreen],
  queued: ["tasks.bucket.queued", styles.tagNeutral],
  done: ["tasks.bucket.done", styles.tagGreen],
};

const TIMELINE_TITLE: Record<string, MessageKey> = {
  "工单已创建": "detail.tl.ticketCreated",
  "工单结束": "detail.tl.ticketEnded",
  "执行开始": "detail.tl.assignmentStarted",
  "执行结束": "detail.tl.assignmentEnded",
  "报告已生成": "detail.tl.reportGenerated",
  "等待人工处理": "detail.tl.waitingManual",
  "人工已处理": "detail.tl.manualResolved",
  "回复已送达": "detail.tl.replySent",
  "回复发送失败": "detail.tl.replyFailed",
  "触发接单": "detail.tl.triggerReceived",
  "手动创建": "detail.tl.manualCreated",
  "执行线程已关联": "detail.tl.threadLinked",
  "人工消息": "detail.tl.humanMessage",
  "后续触发已并入": "detail.tl.fannedOut",
  "重新派工": "detail.tl.reassigned",
  "预算已调整": "detail.tl.budgetAdjusted",
  "任务说明已更新": "detail.tl.briefUpdated",
  "重新运行": "detail.tl.rerun",
};

function timelineTitle(title: string): string {
  const key = TIMELINE_TITLE[title];
  return key ? t(key, getLocale()) : title;
}

const KIND_LABEL: Record<string, string> = {
  trigger: "Trigger",
  gate: "Gate",
  eval: "Eval",
  ticket: "Ticket",
  assignment: "Assign",
  execution: "Execution",
  report: "Report",
  attention: "Attention",
  channel: "Reply",
  error: "Error",
};

function toneClass(item: TicketTimelineItem): string {
  if (item.tone === "danger" || item.tone === "red" || item.kind === "error") {
    return styles.dotRed;
  }
  if (item.tone === "warn" || item.tone === "amber") return styles.dotAmber;
  if (item.tone === "success" || item.tone === "green") return styles.dotGreen;
  if (item.tone === "neutral") return styles.dotHollow;
  return styles.dotBlue;
}

const REPORT_META: Record<string, [MessageKey, string]> = {
  ready: ["detail.report.ready", styles.tagGreen],
  failed: ["detail.report.failed", styles.tagRed],
  blocked: ["detail.report.blocked", styles.tagRed],
  waiting: ["detail.report.waiting", styles.tagNeutral],
};

function timeOf(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString(getLocale(), { hour: "2-digit", minute: "2-digit" });
}

function sizeLabel(bytes: number): string {
  if (!bytes) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function errorText(error: unknown): string {
  return error instanceof Error
    ? error.message
    : t("detail.errorFallback", getLocale());
}

/**
 * Right pane of the tasks page (prototype `renderTaskDetail`): header +
 * actions, immutable mandate, task timeline, report/artifacts.
 *
 * The three actions are real: 重新派工 requeues, 追加预算 raises the ceiling,
 * 停止 ends the ticket (confirm required).
 */
export function TicketDetailPanel({ ticketId, onBack, onDeleted }: Props) {
  const tr = useT();
  const detail = useTicketDetail(ticketId);
  const timeline = useTicketTimeline(ticketId);
  const stop = useStopTicket();
  const reassign = useReassignTicket();
  const rerun = useRerunTicket();
  const editTicket = useUpdateTicket();
  const remove = useDeleteTicket();
  const addBudget = useAddBudget();
  const attentions = useAttentions();
  const answer = useAnswerAttention();
  const { user } = useSession();
  const canTicket = useCan("ticket:write");
  const canAttention = useCan("attention:write");
  const canWrite = canTicket && canAttention;
  const userId = user?.userId;
  const isAdmin = Boolean(user?.permissions?.includes("*"));
  const toast = useToast();
  const [confirmStop, setConfirmStop] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [editTitle, setEditTitle] = useState("");
  const [editInstruction, setEditInstruction] = useState("");
  const [budgetOpen, setBudgetOpen] = useState(false);
  const [yuan, setYuan] = useState("1");
  const [reassignExecutor, setReassignExecutor] = useState("");
  const [previewArtifact, setPreviewArtifact] = useState<TicketArtifact | null>(null);
  const previewQuery = useQuery({
    queryKey: ["workspace-file", ticketId, previewArtifact?.ref ?? ""],
    queryFn: () => workspace.file(
      `ticket:${ticketId}`, previewArtifact?.ref ?? "",
    ),
    enabled: previewArtifact !== null && previewArtifact.kind === "file",
  });

  if (!ticketId) {
    return (
      <div className={styles.empty}>
        <Empty title={tr("detail.selectTitle")} hint={tr("detail.selectHint")} />
      </div>
    );
  }
  if (detail.isLoading) return <Loading label={tr("detail.loading")} />;
  if (detail.isError) {
    return (
      <ErrorState
        message={tr("detail.loadError")}
        onRetry={() => void detail.refetch()}
      />
    );
  }
  const data = detail.data;
  if (!data) return null;
  const ticket = data;
  const canOperate = canWrite && canWriteTicket(data, userId, isAdmin);
  const isOwner = data.ownerId === userId || (!data.ownerId && isAdmin);
  const sharedReadOnly = isSharedReadOnlyTicket(data, userId);

  const bucketMeta = BUCKET_META[data.bucket] ?? BUCKET_META.queued;
  const statusLabel = tr(bucketMeta[0]);
  const statusTone = bucketMeta[1];
  const ended = data.state === "ended";
  const attentionPending = data.bucket === "attention";
  const sourceLabel = data.sourceName
    ?? (data.sourceId ? data.sourceId.slice(0, 14) : tr("detail.manualCreated"));
  const sourceIdSet = Boolean(data.sourceId);
  const actor = data.actor?.name ?? tr("detail.system");
  const executor = data.executor === "builtin" || !data.executor
    ? tr("detail.builtinExecutor")
    : tr("detail.executorLabel", { executor: data.executor });
  const pendingAttention = pendingInbox(attentions.data?.items).find(
    (item) => item.ticketId === ticketId,
  );
  const budgetCap = data.budget?.maxCostMicros ?? data.budget?.max_cost_micros;
  const budgetPct = budgetCap
    ? Math.min(100, Math.round(((data.costMicros ?? 0) / budgetCap) * 100))
    : 0;
  const facts = data.report?.facts ?? {};
  const reportWaitingAfterEnd =
    ended && data.report?.state === "waiting";
  const reportMeta = REPORT_META[data.report?.state ?? "ready"];
  const reportLabel = reportWaitingAfterEnd
    ? tr("detail.report.endAfterWait")
    : reportMeta
      ? tr(reportMeta[0])
      : (data.report?.state ?? "—");
  const reportTone = reportWaitingAfterEnd
    ? styles.tagNeutral
    : (reportMeta?.[1] ?? styles.tagNeutral);

  function exportReport() {
    const payload = {
      ticket: data,
      timeline: timeline.data?.items ?? [],
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${ticket.ticketId}.json`;
    anchor.click();
    URL.revokeObjectURL(url);
    toast.success(tr("detail.exportSuccess"));
  }

  function submitBudget() {
    const amount = Number(yuan);
    if (!Number.isFinite(amount) || amount <= 0) {
      toast.warning(tr("detail.budgetPositive"));
      return;
    }
    addBudget.mutate(
      { ticketId: ticket.ticketId, additionalCostMicros: Math.round(amount * 1_000_000) },
      {
        onSuccess: () => {
          setBudgetOpen(false);
          toast.success(tr("detail.budgetAdded", { amount: amount.toFixed(2) }));
        },
        onError: (error) => toast.error(
          tr("detail.budgetAddFailed", { error: errorText(error) }),
        ),
      },
    );
  }

  function doReassign() {
    const nextExecutor = (
      reassignExecutor || ticket.executor || "builtin"
    ) as "builtin" | "codex" | "claude_code" | "dsh";
    reassign.mutate(
      { ticketId: ticket.ticketId, executor: nextExecutor },
      {
        onSuccess: () => {
          setReassignExecutor("");
          toast.success(tr("detail.reassigned"));
        },
        onError: (error) => toast.error(
          tr("detail.reassignFailed", { error: errorText(error) }),
        ),
      },
    );
  }

  return (
    <div className={styles.panel} data-testid="ticket-detail">
      <div className={styles.head}>
        {onBack ? (
          <Button
            size="sm"
            variant="ghost"
            className={styles.mobileBack}
            data-testid="detail-back"
            onClick={onBack}
          >
            {tr("detail.back")}
          </Button>
        ) : null}
        <div className={styles.headMain}>
          <h2 className={styles.title} title={data.title}>{data.title}</h2>
          <div className={styles.meta}>
            <span className={`${styles.tag} ${statusTone}`}>{statusLabel}</span>
            {sharedReadOnly ? (
              <span className={styles.tag} data-testid="ticket-readonly-tag">
                {tr("detail.sharedReadOnly")}
              </span>
            ) : null}
            <span className={styles.tag}>{data.strength}</span>
            <span className={styles.tag}>
              {tr("detail.policyVersion", { n: data.policyVersion ?? 1 })}
            </span>
            <span className={styles.tag}>{executor}</span>
            <span className={styles.metaText}>
              {sourceLabel} · @{actor} · {timeAgo(data.createdAt)}
            </span>
            <code className={styles.idChip} title={tr("detail.ticketIdTitle")}>
              {data.ticketId}
            </code>
          </div>
        </div>
        {/* Actions follow the task state: an open task can be re-queued,
            funded or cancelled; an ended one can be re-run, edited or
            deleted. All six at once squeezed the title to a character per
            line on narrower panes. */}
        <div className={styles.actions}>
          {ended ? (
            <>
              <Button
                size="sm"
                variant="outline"
                data-testid="detail-rerun"
                loading={rerun.isPending}
                disabled={!canOperate}
                title={tr("detail.rerunTitle")}
                onClick={() => rerun.mutate(data.ticketId, {
                  onSuccess: () => toast.success(tr("detail.rerunSuccess")),
                  onError: (error) => toast.error(
                    tr("detail.rerunFailed", { error: errorText(error) }),
                  ),
                })}
              >
                {tr("detail.rerun")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                data-testid="detail-edit"
                disabled={!canOperate}
                title={tr("detail.editTitle")}
                onClick={() => {
                  setEditTitle(data.title);
                  setEditInstruction(data.instruction ?? "");
                  setEditOpen(true);
                }}
              >
                {tr("detail.edit")}
              </Button>
              <Button
                size="sm"
                variant="outlineDanger"
                data-testid="detail-delete"
                disabled={!canOperate}
                title={tr("detail.deleteTitle")}
                onClick={() => setConfirmDelete(true)}
              >
                {tr("detail.delete")}
              </Button>
            </>
          ) : (
            <>
              <select
                aria-label={tr("detail.reassignExecutorAria")}
                data-testid="detail-executor-select"
                value={reassignExecutor || data.executor || "builtin"}
                disabled={!canOperate || attentionPending}
                onChange={(event) => setReassignExecutor(event.target.value)}
                style={{ fontSize: 12, padding: "4px 6px" }}
              >
                <option value="builtin">{tr("page.tasks.executorBuiltin")}</option>
                <option value="codex">{tr("page.tasks.executorCodex")}</option>
                <option value="claude_code">{tr("page.tasks.executorClaude")}</option>
                <option value="dsh">{tr("page.tasks.executorDsh")}</option>
              </select>
              <Button
                size="sm"
                variant="outline"
                data-testid="detail-reassign"
                loading={reassign.isPending}
                disabled={!canOperate || attentionPending}
                title={
                  attentionPending
                    ? tr("detail.reassignAttentionBlocked")
                    : tr("detail.reassignHint")
                }
                onClick={doReassign}
              >
                {tr("detail.reassign")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                data-testid="detail-budget"
                disabled={!canOperate}
                onClick={() => setBudgetOpen(true)}
              >
                {tr("detail.addBudget")}
              </Button>
              <Button
                size="sm"
                variant="outlineDanger"
                data-testid="drawer-stop"
                disabled={!canOperate}
                onClick={() => setConfirmStop(true)}
              >
                {tr("detail.cancelTask")}
              </Button>
            </>
          )}
        </div>
      </div>

      {isOwner ? (
        <section className={styles.panelCard} data-testid="ticket-sharing">
          <div className={styles.panelHead}>
            <b>{tr("detail.sharing")}</b>
            <span className={styles.panelSub}>{tr("detail.sharingHint")}</span>
          </div>
          <div className={styles.shareBox}>
            <GroupGrantPicker
              resourceType="ticket"
              resourceKey={data.ticketId}
              canEdit={isOwner}
              onNotice={(message) => toast.success(message)}
              onError={(message) => toast.error(message)}
            />
          </div>
        </section>
      ) : null}

      {pendingAttention?.kind === "approval" ? (
        <ApprovalCard
          attention={pendingAttention}
          busy={answer.isPending}
          readOnly={!canOperate || Boolean(pendingAttention.readOnly)}
          onAnswer={(attentionId, decision) =>
            answer.mutate(
              { attentionId, decision },
              {
                onSuccess: () => {
                  void detail.refetch();
                  void timeline.refetch();
                },
              },
            )}
        />
      ) : pendingAttention ? (
        <div className={styles.attentionBlock} data-testid="ticket-attention">
          <b>{tr("detail.needsAttention")}</b>
          <span>
            {String((pendingAttention.payload as { summary?: string }).summary
              ?? pendingAttention.kind)}
          </span>
        </div>
      ) : null}

      <section className={styles.panelCard} data-testid="task-instruction">
        <div className={styles.panelHead}>
          <b>{tr("detail.taskContent")}</b>
          <span className={styles.panelSub}>{tr("detail.taskContentSub")}</span>
        </div>
        <p className={styles.instruction}>
          {data.instruction || tr("detail.noInstruction")}
        </p>
      </section>

      <section className={styles.panelCard}>
        <div className={styles.panelHead}>
          <b>{tr("detail.mandate")}</b>
          <span className={styles.panelSub}>{tr("detail.mandateSub")}</span>
          <span className={styles.spacer} />
          <span className={styles.tag}>policy v{data.policyVersion ?? 1}</span>
        </div>
        <dl className={styles.dl}>
          <dt>scope</dt>
          <dd>
            {data.scope.length
              ? data.scope.map((item) => <code key={item}>{item}</code>)
              : "—"}
          </dd>
          <dt>strength</dt>
          <dd>
            {data.strength}
            {data.strength === "explicit"
              ? tr("detail.strengthExplicit")
              : tr("detail.strengthInferred")}
          </dd>
          <dt>{tr("detail.requester")}</dt>
          <dd>
            {sourceIdSet ? (
              <span className={styles.mutedInline}>{sourceLabel} · </span>
            ) : null}
            <span className={styles.actorChip}>{actor}</span>
          </dd>
          <dt>{tr("detail.budget")}</dt>
          <dd>
            {budgetCap ? (
              <>
                <b className={styles.costNow}>{fmtCost(data.costMicros)}</b>
                <span className={styles.mutedInline}>/ {fmtCost(budgetCap)}</span>
              </>
            ) : (
              <span className={styles.mutedInline}>{tr("detail.noLimit")}</span>
            )}
          </dd>
        </dl>
        {budgetCap ? (
          <div className={styles.budgetMeter}>
            <div className={styles.budgetBar} data-testid="budget-bar">
              <i
                className={budgetPct >= 80 ? styles.budgetFillWarn : styles.budgetFill}
                style={{ width: `${budgetPct}%` }}
              />
            </div>
            <div className={styles.budgetMeta}>
              <span>{tr("detail.usedPct", { pct: budgetPct })}</span>
              {budgetPct >= 80 && data.state !== "ended" ? (
                <span className={styles.budgetAlert}>{tr("detail.budgetAlert")}</span>
              ) : null}
            </div>
          </div>
        ) : null}
      </section>

      <section className={styles.panelCard}>
        <div className={styles.panelHead}>
          <b>{tr("detail.timeline")}</b>
          <span className={styles.panelSub}>
            Trigger → Ticket → Assign → Report → Attention
          </span>
        </div>
        {timeline.isLoading ? (
          <p className={styles.muted}>{tr("detail.timelineLoading")}</p>
        ) : timeline.isError ? (
          <p className={styles.error}>{tr("detail.timelineError")}</p>
        ) : (timeline.data?.items.length ?? 0) === 0 ? (
          <p className={styles.muted}>{tr("detail.timelineEmpty")}</p>
        ) : (
          <ul className={styles.timeline}>
            {(timeline.data?.items ?? []).slice(-30).map((item) => (
              <li key={item.id} className={styles.tlItem}>
                <span className={styles.tlTime}>{timeOf(item.at)}</span>
                <span className={`${styles.dot} ${toneClass(item)}`} />
                <span className={styles.tlKind}>
                  {KIND_LABEL[item.kind] ?? item.kind}
                </span>
                <span
                  className={styles.tlText}
                  title={[timelineTitle(item.title), item.description]
                    .filter(Boolean).join(" · ")}
                >
                  {timelineTitle(item.title)}
                  {item.description ? (
                    <span className={styles.tlDesc}> · {item.description}</span>
                  ) : null}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {data.report ? (
        <section className={styles.panelCard} data-testid="ticket-report">
          <div className={styles.panelHead}>
            <b>{tr("detail.report")}</b>
            <span className={`${styles.tag} ${reportTone}`}>{reportLabel}</span>
          </div>
          <p className={styles.report}>
            {formatSummary(data.report.summary, data.state === "ended")}
          </p>
          {Object.keys(facts).length ? (
            <div className={styles.facts}>
              {Object.entries(facts).map(([key, value]) => {
                const fact = formatFact(key, value);
                return (
                  <span key={key} className={styles.fact}>
                    <span>{fact.label}</span>
                    <b>{fact.value}</b>
                  </span>
                );
              })}
            </div>
          ) : null}
        </section>
      ) : null}

      <section className={styles.panelCard}>
        <div className={styles.panelHead}>
          <b>{tr("detail.artifacts")}</b>
          <span className={styles.panelSub}>Artifacts</span>
          <span className={styles.spacer} />
          <Button size="sm" variant="ghost" onClick={exportReport}>
            {tr("detail.export")}
          </Button>
        </div>
        {data.artifacts?.length ? (
          <ul className={styles.artifacts}>
            {data.artifacts.map((item) => (
              <li key={item.artifactId}>
                <span className={styles.artifactIcon} aria-hidden="true">▤</span>
                <span className={styles.artifactName} title={item.ref}>
                  {item.kind === "file" ? item.ref : `${item.kind} · ${item.ref}`}
                </span>
                {item.size ? (
                  <span className={styles.artifactSize}>{sizeLabel(item.size)}</span>
                ) : null}
                {item.kind === "file" ? (
                  <button
                    type="button"
                    className={styles.artifactLink}
                    data-testid="artifact-preview"
                    onClick={() => setPreviewArtifact(item)}
                  >
                    {tr("detail.preview")}
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        ) : (
          <div className={styles.artifactsEmpty}>
            <p>{tr("detail.noArtifacts")}</p>
            <span>{tr("detail.noArtifactsHint")}</span>
          </div>
        )}
      </section>

      <Dialog
        open={editOpen}
        onOpenChange={setEditOpen}
        title={tr("detail.editDialogTitle")}
        description={tr("detail.editDialogDesc")}
        footer={
          <>
            <Button variant="secondary" onClick={() => setEditOpen(false)}>
              {tr("detail.cancel")}
            </Button>
            <Button
              data-testid="ticket-edit-save"
              loading={editTicket.isPending}
              disabled={!editTitle.trim()}
              onClick={() => editTicket.mutate({
                ticketId: data.ticketId,
                title: editTitle.trim(),
                content: editInstruction.trim(),
              }, {
                onSuccess: () => {
                  setEditOpen(false);
                  toast.success(tr("detail.updated"));
                },
                onError: (error) => toast.error(
                  tr("detail.saveFailed", { error: errorText(error) }),
                ),
              })}
            >
              {tr("detail.save")}
            </Button>
          </>
        }
      >
        <label className={styles.budgetLabel}>
          {tr("detail.title")}
          <input
            data-testid="ticket-edit-title"
            value={editTitle}
            maxLength={200}
            onChange={(event) => setEditTitle(event.target.value)}
          />
        </label>
        <label className={styles.budgetLabel}>
          {tr("detail.taskBrief")}
          <textarea
            data-testid="ticket-edit-instruction"
            rows={7}
            maxLength={4000}
            value={editInstruction}
            onChange={(event) => setEditInstruction(event.target.value)}
          />
        </label>
      </Dialog>

      <Dialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title={tr("detail.deleteDialogTitle")}
        description={tr("detail.deleteDialogDesc")}
        footer={
          <>
            <Button variant="secondary" onClick={() => setConfirmDelete(false)}>
              {tr("detail.cancel")}
            </Button>
            <Button
              variant="danger"
              data-testid="confirm-delete"
              loading={remove.isPending}
              onClick={() => remove.mutate(data.ticketId, {
                onSuccess: () => {
                  setConfirmDelete(false);
                  toast.success(tr("detail.deleted"));
                  onDeleted?.();
                },
                onError: (error) => toast.error(
                  tr("detail.deleteFailed", { error: errorText(error) }),
                ),
              })}
            >
              {tr("detail.confirmDelete")}
            </Button>
          </>
        }
      >
        <p>{tr("detail.confirmDeleteText", { title: data.title })}</p>
      </Dialog>

      <Dialog
        open={previewArtifact !== null}
        onOpenChange={(open) => { if (!open) setPreviewArtifact(null); }}
        title={previewArtifact
          ? tr("detail.artifactPreviewTitle", { ref: previewArtifact.ref })
          : tr("detail.artifactPreviewFallback")}
        description={tr("detail.artifactPreviewDesc")}
        width={760}
      >
        {previewQuery.isLoading ? <Loading label={tr("detail.readingFile")} /> : previewQuery.isError ? (
          <ErrorState
            message={tr("detail.readFileFailed")}
            onRetry={() => void previewQuery.refetch()}
          />
        ) : previewQuery.data ? (
          <div className={styles.artifactPreview}>
            <MarkdownView content={previewQuery.data.content} />
          </div>
        ) : null}
      </Dialog>

      <Dialog
        open={confirmStop}
        onOpenChange={setConfirmStop}
        title={tr("detail.stopDialogTitle")}
        description={tr("detail.stopDialogDesc")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmStop(false)}>
              {tr("detail.cancel")}
            </Button>
            <Button
              variant="danger"
              data-testid="confirm-stop"
              loading={stop.isPending}
              onClick={() =>
                stop.mutate(data.ticketId, {
                  onSuccess: () => {
                    setConfirmStop(false);
                    toast.success(tr("detail.stopSuccess"));
                  },
                  onError: (error) => toast.error(
                    tr("detail.stopFailed", { error: errorText(error) }),
                  ),
                })
              }
            >
              {tr("detail.confirmStop")}
            </Button>
          </>
        }
      >
        <p>{tr("detail.stopNote")}</p>
      </Dialog>

      <Dialog
        open={budgetOpen}
        onOpenChange={setBudgetOpen}
        title={tr("detail.addBudgetDialogTitle")}
        description={tr("detail.addBudgetDialogDesc")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setBudgetOpen(false)}>
              {tr("detail.cancel")}
            </Button>
            <Button
              data-testid="budget-submit"
              loading={addBudget.isPending}
              onClick={submitBudget}
            >
              {tr("detail.add")}
            </Button>
          </>
        }
      >
        <label className={styles.budgetLabel}>
          {tr("detail.addAmount")}
          <input
            data-testid="budget-amount"
            type="number"
            min="0.01"
            step="0.5"
            value={yuan}
            onChange={(event) => setYuan(event.target.value)}
          />
        </label>
        <p className={styles.muted}>
          {tr("detail.budgetCurrent", {
            cap: budgetCap ? fmtCost(budgetCap) : tr("detail.noLimit"),
            used: fmtCost(data.costMicros),
          })}
        </p>
      </Dialog>
    </div>
  );
}

