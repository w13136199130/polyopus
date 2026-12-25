import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Dialog, Empty, ErrorState, Loading, useToast } from "@/components/ui";
import { workspace } from "@/lib/api/endpoints";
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

const BUCKET_META: Record<string, [string, string]> = {
  attention: ["待我决定", styles.tagRed],
  running: ["运行中", styles.tagGreen],
  queued: ["排队中", styles.tagNeutral],
  done: ["已完成", styles.tagGreen],
};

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

const REPORT_META: Record<string, [string, string]> = {
  ready: ["已完成", styles.tagGreen],
  failed: ["失败", styles.tagRed],
  blocked: ["受阻", styles.tagRed],
  waiting: ["等待中", styles.tagNeutral],
};

function timeOf(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

function sizeLabel(bytes: number): string {
  if (!bytes) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败，请重试";
}

/**
 * Right pane of the tasks page (prototype `renderTaskDetail`): header +
 * actions, immutable mandate, task timeline, report/artifacts.
 *
 * The three actions are real: 重新派工 requeues, 追加预算 raises the ceiling,
 * 停止 ends the ticket (confirm required).
 */
export function TicketDetailPanel({ ticketId, onBack, onDeleted }: Props) {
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
        <Empty title="选择一个任务" hint="左侧任务卡会在这里展开授权范围、任务线与产物。" />
      </div>
    );
  }
  if (detail.isLoading) return <Loading label="载入任务详情…" />;
  if (detail.isError) {
    return (
      <ErrorState
        message="任务详情加载失败"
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

  const [statusLabel, statusTone] = BUCKET_META[data.bucket] ?? BUCKET_META.queued;
  const ended = data.state === "ended";
  const attentionPending = data.bucket === "attention";
  const sourceLabel = data.sourceName
    ?? (data.sourceId ? data.sourceId.slice(0, 14) : "手动创建");
  const sourceIdSet = Boolean(data.sourceId);
  const actor = data.actor?.name ?? "系统";
  const executor = data.executor === "builtin" || !data.executor
    ? "内置执行器"
    : `${data.executor} 执行器`;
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
  const [reportLabel, reportTone] = reportWaitingAfterEnd
    ? ["已结束", styles.tagNeutral]
    : REPORT_META[data.report?.state ?? "ready"]
      ?? [data.report?.state ?? "—", styles.tagNeutral];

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
    toast.success("已导出任务报告（JSON）。");
  }

  function submitBudget() {
    const amount = Number(yuan);
    if (!Number.isFinite(amount) || amount <= 0) {
      toast.warning("请输入大于 0 的金额。");
      return;
    }
    addBudget.mutate(
      { ticketId: ticket.ticketId, additionalCostMicros: Math.round(amount * 1_000_000) },
      {
        onSuccess: () => {
          setBudgetOpen(false);
          toast.success(`已追加预算 ¥${amount.toFixed(2)}。`);
        },
        onError: (error) => toast.error(`追加预算失败：${errorText(error)}`),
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
          toast.success("已重新排队，执行器会重新领取该任务。");
        },
        onError: (error) => toast.error(`重新派工失败：${errorText(error)}`),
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
            ← 返回列表
          </Button>
        ) : null}
        <div className={styles.headMain}>
          <h2 className={styles.title} title={data.title}>{data.title}</h2>
          <div className={styles.meta}>
            <span className={`${styles.tag} ${statusTone}`}>{statusLabel}</span>
            {sharedReadOnly ? (
              <span className={styles.tag} data-testid="ticket-readonly-tag">
                共享只读
              </span>
            ) : null}
            <span className={styles.tag}>{data.strength}</span>
            <span className={styles.tag}>策略 v{data.policyVersion ?? 1}</span>
            <span className={styles.tag}>{executor}</span>
            <span className={styles.metaText}>
              {sourceLabel} · @{actor} · {timeAgo(data.createdAt)}
            </span>
            <code className={styles.idChip} title="任务 ID">{data.ticketId}</code>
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
                title="重新排队并执行此任务"
                onClick={() => rerun.mutate(data.ticketId, {
                  onSuccess: () => toast.success("已重新排队，执行器会再次领取该任务。"),
                  onError: (error) => toast.error(`再次运行失败：${errorText(error)}`),
                })}
              >
                再次运行
              </Button>
              <Button
                size="sm"
                variant="outline"
                data-testid="detail-edit"
                disabled={!canOperate}
                title="编辑标题与任务说明；再次运行会使用新说明"
                onClick={() => {
                  setEditTitle(data.title);
                  setEditInstruction(data.instruction ?? "");
                  setEditOpen(true);
                }}
              >
                编辑
              </Button>
              <Button
                size="sm"
                variant="outlineDanger"
                data-testid="detail-delete"
                disabled={!canOperate}
                title="删除此任务记录"
                onClick={() => setConfirmDelete(true)}
              >
                删除
              </Button>
            </>
          ) : (
            <>
              <select
                aria-label="重新派工执行器"
                data-testid="detail-executor-select"
                value={reassignExecutor || data.executor || "builtin"}
                disabled={!canOperate || attentionPending}
                onChange={(event) => setReassignExecutor(event.target.value)}
                style={{ fontSize: 12, padding: "4px 6px" }}
              >
                <option value="builtin">内置执行器</option>
                <option value="codex">Codex（ACP）</option>
                <option value="claude_code">Claude Code（ACP）</option>
                <option value="dsh">DSH（ACP）</option>
              </select>
              <Button
                size="sm"
                variant="outline"
                data-testid="detail-reassign"
                loading={reassign.isPending}
                disabled={!canOperate || attentionPending}
                title={
                  attentionPending
                    ? "先处理待决审批，再重新派工"
                    : "结束当前执行并重新排队"
                }
                onClick={doReassign}
              >
                重新派工
              </Button>
              <Button
                size="sm"
                variant="outline"
                data-testid="detail-budget"
                disabled={!canOperate}
                onClick={() => setBudgetOpen(true)}
              >
                追加预算
              </Button>
              <Button
                size="sm"
                variant="outlineDanger"
                data-testid="drawer-stop"
                disabled={!canOperate}
                onClick={() => setConfirmStop(true)}
              >
                取消任务
              </Button>
            </>
          )}
        </div>
      </div>

      {isOwner ? (
        <section className={styles.panelCard} data-testid="ticket-sharing">
          <div className={styles.panelHead}>
            <b>共享</b>
            <span className={styles.panelSub}>
              指定用户或分组可只读查看；写操作仍归创建者或被指派者
            </span>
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
          <b>需要处理</b>
          <span>
            {String((pendingAttention.payload as { summary?: string }).summary
              ?? pendingAttention.kind)}
          </span>
        </div>
      ) : null}

      <section className={styles.panelCard} data-testid="task-instruction">
        <div className={styles.panelHead}>
          <b>任务内容</b>
          <span className={styles.panelSub}>执行器收到的指令</span>
        </div>
        <p className={styles.instruction}>
          {data.instruction || "无任务说明"}
        </p>
      </section>

      <section className={styles.panelCard}>
        <div className={styles.panelHead}>
          <b>授权范围</b>
          <span className={styles.panelSub}>Mandate · 不可变</span>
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
            {data.strength === "explicit" ? "（用户明确请求）" : "（系统推断）"}
          </dd>
          <dt>发起人</dt>
          <dd>
            {sourceIdSet ? (
              <span className={styles.mutedInline}>{sourceLabel} · </span>
            ) : null}
            <span className={styles.actorChip}>{actor}</span>
          </dd>
          <dt>预算</dt>
          <dd>
            {budgetCap ? (
              <>
                <b className={styles.costNow}>{fmtCost(data.costMicros)}</b>
                <span className={styles.mutedInline}>/ {fmtCost(budgetCap)}</span>
              </>
            ) : (
              <span className={styles.mutedInline}>未设置上限</span>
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
              <span>已用 {budgetPct}%</span>
              {budgetPct >= 80 && data.state !== "ended" ? (
                <span className={styles.budgetAlert}>接近或已超预算</span>
              ) : null}
            </div>
          </div>
        ) : null}
      </section>

      <section className={styles.panelCard}>
        <div className={styles.panelHead}>
          <b>任务线</b>
          <span className={styles.panelSub}>
            Trigger → Ticket → Assign → Report → Attention
          </span>
        </div>
        {timeline.isLoading ? (
          <p className={styles.muted}>载入时间线…</p>
        ) : timeline.isError ? (
          <p className={styles.error}>时间线加载失败</p>
        ) : (timeline.data?.items.length ?? 0) === 0 ? (
          <p className={styles.muted}>还没有时间线记录。</p>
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
                  title={[item.title, item.description].filter(Boolean).join(" · ")}
                >
                  {item.title}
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
            <b>报告</b>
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
          <b>产物</b>
          <span className={styles.panelSub}>Artifacts</span>
          <span className={styles.spacer} />
          <Button size="sm" variant="ghost" onClick={exportReport}>
            导出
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
                    预览
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        ) : (
          <div className={styles.artifactsEmpty}>
            <p>还没有产物</p>
            <span>
              只返回文本的任务不产生文件；需要文件时，在任务说明里写明要写入的文件名。
            </span>
          </div>
        )}
      </section>

      <Dialog
        open={editOpen}
        onOpenChange={setEditOpen}
        title="编辑任务"
        description="仅已结束/失败的任务可编辑；保存后再次运行会使用新说明。"
        footer={
          <>
            <Button variant="secondary" onClick={() => setEditOpen(false)}>取消</Button>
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
                  toast.success("任务已更新；再次运行会使用新说明。");
                },
                onError: (error) => toast.error(`保存失败：${errorText(error)}`),
              })}
            >
              保存
            </Button>
          </>
        }
      >
        <label className={styles.budgetLabel}>
          标题
          <input
            data-testid="ticket-edit-title"
            value={editTitle}
            maxLength={200}
            onChange={(event) => setEditTitle(event.target.value)}
          />
        </label>
        <label className={styles.budgetLabel}>
          任务说明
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
        title="删除任务"
        description="删除任务记录、报告与时间线；审计、用量与执行事件保留。"
        footer={
          <>
            <Button variant="secondary" onClick={() => setConfirmDelete(false)}>取消</Button>
            <Button
              variant="danger"
              data-testid="confirm-delete"
              loading={remove.isPending}
              onClick={() => remove.mutate(data.ticketId, {
                onSuccess: () => {
                  setConfirmDelete(false);
                  toast.success("任务已删除");
                  onDeleted?.();
                },
                onError: (error) => toast.error(`删除失败：${errorText(error)}`),
              })}
            >
              确认删除
            </Button>
          </>
        }
      >
        <p>确定删除「{data.title}」？此操作不可撤销。</p>
      </Dialog>

      <Dialog
        open={previewArtifact !== null}
        onOpenChange={(open) => { if (!open) setPreviewArtifact(null); }}
        title={previewArtifact ? `产物 · ${previewArtifact.ref}` : "产物预览"}
        description="只读预览工作区文件；大小与 sha256 已登记。"
        width={760}
      >
        {previewQuery.isLoading ? <Loading label="读取文件…" /> : previewQuery.isError ? (
          <ErrorState message="文件读取失败" onRetry={() => void previewQuery.refetch()} />
        ) : previewQuery.data ? (
          <div className={styles.artifactPreview}>
            <MarkdownView content={previewQuery.data.content} />
          </div>
        ) : null}
      </Dialog>

      <Dialog
        open={confirmStop}
        onOpenChange={setConfirmStop}
        title="取消任务"
        description="取消会结束当前执行并收尾工单；已产生的消耗与产物保留。"
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmStop(false)}>取消</Button>
            <Button
              variant="danger"
              data-testid="confirm-stop"
              loading={stop.isPending}
              onClick={() =>
                stop.mutate(data.ticketId, {
                  onSuccess: () => {
                    setConfirmStop(false);
                    toast.success("任务已取消并进入已完成。");
                  },
                  onError: (error) => toast.error(`取消失败：${errorText(error)}`),
                })
              }
            >
              确认取消
            </Button>
          </>
        }
      >
        <p>已生成的内容会保留，任务进入「已完成」。</p>
      </Dialog>

      <Dialog
        open={budgetOpen}
        onOpenChange={setBudgetOpen}
        title="追加预算"
        description="预算上限只增不减；mandate 保持不变。"
        footer={
          <>
            <Button variant="ghost" onClick={() => setBudgetOpen(false)}>取消</Button>
            <Button
              data-testid="budget-submit"
              loading={addBudget.isPending}
              onClick={submitBudget}
            >
              追加
            </Button>
          </>
        }
      >
        <label className={styles.budgetLabel}>
          追加金额（元）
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
          当前上限 {budgetCap ? fmtCost(budgetCap) : "未设置"}，已用 {fmtCost(data.costMicros)}。
        </p>
      </Dialog>
    </div>
  );
}

