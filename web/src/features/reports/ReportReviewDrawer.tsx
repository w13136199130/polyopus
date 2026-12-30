/** P1-09: report library, extraction recovery and field-level human review. */

import { useMemo, useState } from "react";
import {
  Button,
  Drawer,
  Empty,
  StatusTag,
  type StatusTone,
} from "@/components/ui";
import { apiErrorMessage } from "@/lib/api/client";
import { useSharedUiT } from "@/lib/sharedUiI18n";
import {
  useCancelReportExtraction,
  useReportDocuments,
  useReportReview,
  useReportReviewAction,
  useReportRuns,
  useStartReportExtraction,
  type ReportReviewAction,
  type ReportReviewField,
  type ReportRunSummary,
} from "./api";
import styles from "./ReportReviewDrawer.module.css";

const TERMINAL = new Set(["done", "partial", "failed"]);
const ACTIVE = new Set(["queued", "running"]);

const RUN_STATUS: Record<string, { label: string; tone: StatusTone }> = {
  queued: { label: "排队中", tone: "blue" },
  running: { label: "提取中", tone: "blue" },
  done: { label: "已完成", tone: "green" },
  partial: { label: "部分完成", tone: "amber" },
  failed: { label: "失败", tone: "red" },
  cancelled: { label: "已取消", tone: "neutral" },
};

const FIELD_STATUS: Record<string, { label: string; tone: StatusTone }> = {
  verified: { label: "已验证", tone: "green" },
  accepted: { label: "已接受", tone: "green" },
  corrected: { label: "已人工修正", tone: "green" },
  not_applicable: { label: "不适用", tone: "neutral" },
  conflict: { label: "冲突", tone: "red" },
  unverified: { label: "未验证", tone: "amber" },
  empty: { label: "空值", tone: "neutral" },
  resolved: { label: "冲突已解决", tone: "green" },
};

const ACTION_LABEL: Record<string, string> = {
  accept: "接受",
  not_applicable: "不适用",
  correct: "人工修正",
  resolve_conflict: "解决冲突",
};

function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "string" || typeof value === "number"
    || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value);
}

function formatTime(seconds: number): string {
  if (!seconds) return "—";
  return new Date(seconds * 1000).toLocaleString();
}

interface EditingState {
  fieldKey: string;
  action: "correct" | "resolve_conflict";
  value: string;
  note: string;
}

export interface ReportReviewDrawerProps {
  open: boolean;
  onClose: () => void;
  canWrite: boolean;
}

export function ReportReviewDrawer({
  open, onClose, canWrite,
}: ReportReviewDrawerProps) {
  const t = useSharedUiT();
  const [reportId, setReportId] = useState("");
  const [runId, setRunId] = useState("");
  const [editing, setEditing] = useState<EditingState | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState<string | null>(null);

  const docsQuery = useReportDocuments(open);
  const docs = docsQuery.data ?? [];
  const effectiveReportId = docs.some((doc) => doc.reportId === reportId)
    ? reportId
    : docs[0]?.reportId ?? "";
  const runsQuery = useReportRuns(effectiveReportId || null, open);
  const runs = runsQuery.data ?? [];
  const selectedRun = runs.find((run) => run.runId === runId) ?? runs[0] ?? null;
  const status = selectedRun?.status ?? "";
  const reviewable = selectedRun !== null && TERMINAL.has(status);
  const reviewQuery = useReportReview(
    reviewable && selectedRun ? selectedRun.runId : null,
  );
  const review = reviewQuery.data;
  const reviewAction = useReportReviewAction();
  const startExtraction = useStartReportExtraction(effectiveReportId || null);
  const cancelExtraction = useCancelReportExtraction(effectiveReportId || null);

  const grouped = useMemo(() => {
    const map = new Map<string, { title: string; fields: ReportReviewField[] }>();
    for (const field of review?.fields ?? []) {
      const key = `${field.categoryCode || "public"}::${field.group}`;
      const current = map.get(key) ?? { title: field.group, fields: [] };
      current.fields.push(field);
      map.set(key, current);
    }
    return [...map.values()];
  }, [review?.fields]);

  function selectReport(next: string) {
    setReportId(next);
    setRunId("");
    setEditing(null);
    setError(null);
  }

  function selectRun(next: string) {
    setRunId(next);
    setEditing(null);
    setError(null);
  }

  async function runAction(
    field: ReportReviewField,
    action: ReportReviewAction,
    value?: string,
    note?: string,
  ) {
    if (!selectedRun) return;
    setBusy(field.fieldKey);
    setError(null);
    try {
      await reviewAction.mutateAsync({
        reportId: effectiveReportId,
        runId: selectedRun.runId,
        fieldKey: field.fieldKey,
        action,
        ...(value !== undefined ? { value } : {}),
        note: note ?? "",
      });
      setEditing(null);
    } catch (caught) {
      setError(apiErrorMessage(caught));
    } finally {
      setBusy("");
    }
  }

  async function start(force: boolean, retryOf?: string) {
    setBusy("start");
    setError(null);
    try {
      await startExtraction.mutateAsync({
        ...(force ? { force } : {}),
        ...(retryOf ? { retryOf } : {}),
      });
      setEditing(null);
    } catch (caught) {
      setError(apiErrorMessage(caught));
    } finally {
      setBusy("");
    }
  }

  async function cancel(run: ReportRunSummary) {
    setBusy("cancel");
    setError(null);
    try {
      await cancelExtraction.mutateAsync(run.runId);
      setEditing(null);
    } catch (caught) {
      setError(apiErrorMessage(caught));
    } finally {
      setBusy("");
    }
  }

  return (
    <Drawer
      open={open}
      onOpenChange={(nextOpen) => { if (!nextOpen) onClose(); }}
      title={t("洪评复核")}
      description={t("查看字段状态与原文证据，解决冲突并保留人工修订记录。")}
      width={920}
    >
      <div className={styles.body} data-testid="report-review-drawer">
        {error ? (
          <p className={styles.error} role="alert">{error}</p>
        ) : null}

        {docsQuery.isLoading ? (
          <p className={styles.hint}>{t("正在载入报告…")}</p>
        ) : docsQuery.isError ? (
          <p className={styles.error} role="alert">
            {apiErrorMessage(docsQuery.error)}
          </p>
        ) : docs.length === 0 ? (
          <Empty
            title={t("还没有洪评报告")}
            hint={t("在对话中上传 PDF、DOCX 或 Markdown 洪评报告后，可在这里复核。")}
          />
        ) : (
          <>
            <div className={styles.toolbar}>
              <label className={styles.selectLabel}>
                <span>{t("报告")}</span>
                <select
                  value={effectiveReportId}
                  onChange={(event) => selectReport(event.target.value)}
                  data-testid="report-select"
                >
                  {docs.map((doc) => (
                    <option key={doc.reportId} value={doc.reportId}>
                      {doc.filename}
                    </option>
                  ))}
                </select>
              </label>
              <label className={styles.selectLabel}>
                <span>{t("提取批次")}</span>
                <select
                  value={selectedRun?.runId ?? ""}
                  onChange={(event) => selectRun(event.target.value)}
                  disabled={runs.length === 0}
                  data-testid="report-run-select"
                >
                  {runs.map((run) => (
                    <option key={run.runId} value={run.runId}>
                      {t(RUN_STATUS[run.status]?.label ?? run.status)}
                      {" · "}
                      {run.runId}
                    </option>
                  ))}
                </select>
              </label>
              <div className={styles.runActions}>
                {!selectedRun ? (
                  <Button
                    size="sm"
                    disabled={!canWrite || busy === "start"}
                    onClick={() => void start(false)}
                    data-testid="report-start-extraction"
                  >
                    {t("开始提取")}
                  </Button>
                ) : null}
                {selectedRun && TERMINAL.has(status) ? (
                  <>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={!canWrite || busy === "start"}
                      onClick={() => void start(true)}
                      data-testid="report-restart-extraction"
                    >
                      {t("重新提取")}
                    </Button>
                    {status === "partial" || status === "failed" ? (
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={!canWrite || busy === "start"}
                        onClick={() => void start(false, selectedRun.runId)}
                        data-testid="report-retry-extraction"
                      >
                        {t("重试失败组")}
                      </Button>
                    ) : null}
                  </>
                ) : null}
                {selectedRun && ACTIVE.has(status) ? (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={!canWrite || busy === "cancel"}
                    onClick={() => void cancel(selectedRun)}
                    data-testid="report-cancel-extraction"
                  >
                    {t("取消提取")}
                  </Button>
                ) : null}
              </div>
            </div>

            {runsQuery.isLoading ? (
              <p className={styles.hint}>{t("正在载入提取批次…")}</p>
            ) : runsQuery.isError ? (
              <p className={styles.error} role="alert">
                {apiErrorMessage(runsQuery.error)}
              </p>
            ) : !selectedRun ? (
              <Empty
                title={t("该报告尚未提取")}
                hint={t("点击“开始提取”后会按模型额度执行字段抽取。")}
              />
            ) : ACTIVE.has(status) ? (
              <div className={styles.runState} data-testid="report-run-active">
                <StatusTag tone="blue">
                  {t(RUN_STATUS[status]?.label ?? status)}
                </StatusTag>
                <span>{t("进度 {n}%", { n: Math.round(selectedRun.progress) })}</span>
                <span>{t("阶段：{stage}", { stage: selectedRun.stage })}</span>
              </div>
            ) : reviewable && reviewQuery.isLoading ? (
              <p className={styles.hint}>{t("正在载入字段与证据…")}</p>
            ) : reviewable && reviewQuery.isError ? (
              <Empty
                title={t("该批次没有可复核结果")}
                hint={t("提取失败或结果尚未落库，可重试失败组或重新提取。")}
              />
            ) : reviewable && review ? (
              <>
                <div className={styles.summary} data-testid="report-review-summary">
                  <StatusTag tone={RUN_STATUS[status]?.tone ?? "neutral"}>
                    {t(RUN_STATUS[status]?.label ?? status)}
                  </StatusTag>
                  <span>{t("人工修订 {n} 次", { n: review.review.editCount ?? 0 })}</span>
                  {selectedRun.errorText ? (
                    <span className={styles.warningText}>{selectedRun.errorText}</span>
                  ) : null}
                </div>

                {grouped.length === 0 ? (
                  <Empty title={t("该批次没有可复核字段")} />
                ) : grouped.map((group) => (
                  <section key={group.title} className={styles.group}>
                    <h3>{group.title}</h3>
                    {group.fields.map((field) => {
                      const fieldStatus = FIELD_STATUS[field.status ?? ""]
                        ?? { label: field.status ?? "未知", tone: "neutral" as StatusTone };
                      const isEditing = editing?.fieldKey === field.fieldKey;
                      const editingField = isEditing ? editing : null;
                      return (
                        <article
                          key={field.fieldKey}
                          className={styles.field}
                          data-testid={`review-field-${field.fieldKey}`}
                        >
                          <div className={styles.fieldHead}>
                            <strong>{field.fieldName || t("未命名字段")}</strong>
                            <StatusTag tone={fieldStatus.tone}>
                              {t(fieldStatus.label)}
                            </StatusTag>
                          </div>
                          <div className={styles.valueLine}>
                            <span>{t("值")}</span>
                            <b>{displayValue(field.value)}</b>
                            {field.unit ? <em>{field.unit}</em> : null}
                          </div>
                          <details className={styles.evidence}>
                            <summary>{t("查看证据")}</summary>
                            {field.quote ? (
                              <blockquote>{field.quote}</blockquote>
                            ) : (
                              <p className={styles.hint}>{t("没有引文原文。")}</p>
                            )}
                            <dl className={styles.evidenceGrid}>
                              <dt>{t("页码")}</dt>
                              <dd>
                                {field.pages?.length
                                  ? field.pages.map((page) => t("第 {n} 页", { n: page })).join("、")
                                  : "—"}
                              </dd>
                              <dt>{t("置信度")}</dt>
                              <dd>{field.confidence ?? "—"}</dd>
                              <dt>{t("锚点")}</dt>
                              <dd>{displayValue(field.anchor ?? field.bbox)}</dd>
                            </dl>
                            {field.conflicts?.length ? (
                              <div className={styles.conflicts}>
                                <span>{t("冲突候选")}</span>
                                <ul>
                                  {field.conflicts.map((conflict, index) => (
                                    <li key={index}>
                                      {displayValue(conflict.值)}
                                      {" · "}
                                      {(conflict.依据页码 ?? []).map((page) =>
                                        t("第 {n} 页", { n: page })).join("、")}
                                      {conflict.依据原文
                                        ? ` · ${conflict.依据原文}` : ""}
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            ) : null}
                            {field.reviewedBy ? (
                              <p className={styles.reviewMeta}>
                                {t("复核人：{actor}", { actor: field.reviewedBy })}
                                {field.reviewedAt
                                  ? ` · ${formatTime(field.reviewedAt)}` : ""}
                                {field.reviewNote
                                  ? ` · ${t("备注")}：${field.reviewNote}` : ""}
                              </p>
                            ) : null}
                          </details>

                          <div className={styles.fieldActions}>
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={!canWrite || busy === field.fieldKey}
                              onClick={() => void runAction(field, "accept")}
                            >
                              {t("接受")}
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={!canWrite || busy === field.fieldKey}
                              onClick={() => void runAction(field, "not_applicable")}
                            >
                              {t("不适用")}
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={!canWrite || busy === field.fieldKey}
                              onClick={() => setEditing({
                                fieldKey: field.fieldKey,
                                action: "correct",
                                value: displayValue(field.value).replace("—", ""),
                                note: "",
                              })}
                            >
                              {t("修正")}
                            </Button>
                            {field.conflict ? (
                              <Button
                                size="sm"
                                variant="ghost"
                                disabled={!canWrite || busy === field.fieldKey}
                                onClick={() => setEditing({
                                  fieldKey: field.fieldKey,
                                  action: "resolve_conflict",
                                  value: displayValue(
                                    field.conflicts?.[0]?.值 ?? field.value,
                                  ).replace("—", ""),
                                  note: "",
                                })}
                                data-testid="review-resolve-conflict"
                              >
                                {t("解决冲突")}
                              </Button>
                            ) : null}
                          </div>

                          {isEditing && editingField ? (
                            <div className={styles.editor}>
                              {editingField.action === "resolve_conflict"
                                && field.conflicts?.length ? (
                                <div className={styles.candidateButtons}>
                                  {field.conflicts.map((conflict, index) => (
                                    <Button
                                      key={index}
                                      size="sm"
                                      variant="outline"
                                      onClick={() => setEditing({
                                        ...editingField,
                                        value: displayValue(conflict.值).replace("—", ""),
                                      })}
                                    >
                                      {t("采用")} {displayValue(conflict.值)}
                                    </Button>
                                  ))}
                                </div>
                              ) : null}
                              <input
                                aria-label={t("修正值")}
                                placeholder={t("修正值")}
                                value={editingField.value}
                                onChange={(event) => setEditing({
                                  ...editingField, value: event.target.value,
                                })}
                                data-testid="review-value-input"
                              />
                              <input
                                aria-label={t("复核备注")}
                                placeholder={t("复核备注")}
                                value={editingField.note}
                                onChange={(event) => setEditing({
                                  ...editingField, note: event.target.value,
                                })}
                                data-testid="review-note-input"
                              />
                              <div className={styles.editorActions}>
                                <Button
                                  size="sm"
                                  disabled={
                                    !canWrite
                                    || busy === field.fieldKey
                                    || !editingField.value.trim()
                                  }
                                  onClick={() => void runAction(
                                    field,
                                    editingField.action,
                                    editingField.value,
                                    editingField.note,
                                  )}
                                  data-testid="review-save-edit"
                                >
                                  {t("保存修订")}
                                </Button>
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() => setEditing(null)}
                                >
                                  {t("取消")}
                                </Button>
                              </div>
                            </div>
                          ) : null}
                        </article>
                      );
                    })}
                  </section>
                ))}

                <section className={styles.edits} data-testid="report-review-edits">
                  <h3>{t("修订记录")}（{review.edits.length}）</h3>
                  {review.edits.length === 0 ? (
                    <p className={styles.hint}>{t("尚无人工修订。")}</p>
                  ) : (
                    <ol>
                      {review.edits.map((edit) => (
                        <li key={edit.editId} data-testid="report-review-edit">
                          <div>
                            <strong>{t(ACTION_LABEL[edit.action] ?? edit.action)}</strong>
                            {" · "}
                            {edit.fieldName || edit.fieldKey}
                            {" · "}
                            <time>{formatTime(edit.createdAt)}</time>
                          </div>
                          <div className={styles.diff}>
                            {displayValue(edit.before.值)}
                            {" → "}
                            {displayValue(edit.after.值)}
                          </div>
                          {edit.note ? (
                            <div>{t("备注")}：{edit.note}</div>
                          ) : null}
                          <div>{t("操作人")}：{edit.actorId}</div>
                        </li>
                      ))}
                    </ol>
                  )}
                </section>
              </>
            ) : null}
          </>
        )}
      </div>
    </Drawer>
  );
}
